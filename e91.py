"""
E91 entanglement-based quantum key distribution (QKD) in Qiskit.

Pipeline
--------
1. Source makes N Bell pairs |Phi+> = (|00> + |11>)/sqrt(2).
   Qubit 0 -> Alice, qubit 1 -> Bob.
2. Each round, Alice and Bob independently pick a random measurement angle
   (a direction in the X-Z plane of the Bloch sphere):
       Alice: a1 = 0,     a2 = pi/4, a3 = pi/2
       Bob:   b1 = pi/4,  b2 = pi/2, b3 = 3pi/4
   For |Phi+>, the correlation is E(a, b) = cos(a - b).
3. Sifting: they announce angles (not results) publicly.
       (a2, b1) and (a3, b2) are identical angles -> perfectly correlated -> KEY bits
       (a1, a3) x (b1, b3) -> CHSH test:  S = E11 - E13 + E31 + E33
       Quantum ideal |S| = 2*sqrt(2) ~ 2.83. Classical / eavesdropped |S| <= 2.
4. Error estimation: sacrifice a random sample of key bits to estimate QBER.
5. Accept the key only if |S| > threshold and QBER < threshold.
6. Encrypt the message with a one-time pad (XOR) using the key.

Execution trick: rounds that share the same angle choices are identical
circuits, so we group them. That gives 9 (or 9 x Eve-choices) small circuits,
each run with shots = number of rounds in that group. Each shot is one pair.

NOTE: In this simulation Alice and Bob are in the same circuit / same chip.
It is a faithful model of the protocol and the hardware noise, not secure
communication between two locations (that needs photons over a channel).
"""

from __future__ import annotations

import argparse
import json
import math
import secrets
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from qiskit import ClassicalRegister, QuantumCircuit, QuantumRegister, transpile

ALICE_ANGLES = [0.0, math.pi / 4, math.pi / 2]           # a1, a2, a3
BOB_ANGLES = [math.pi / 4, math.pi / 2, 3 * math.pi / 4]  # b1, b2, b3
EVE_ANGLES = [0.0, math.pi / 2]                           # Eve guesses Z or X

KEY_PAIRS = {(1, 0), (2, 1)}             # (alice_idx, bob_idx) with identical angles
CHSH_TERMS = {(0, 0): +1, (0, 2): -1, (2, 0): +1, (2, 2): +1}

S_THRESHOLD = 2.0       # must beat the classical bound
QBER_THRESHOLD = 0.11   # ~ standard abort threshold for BB84/E91-type protocols


# --------------------------------------------------------------------------- #
# Circuits
# --------------------------------------------------------------------------- #
def measure_at(qc: QuantumCircuit, qubit, angle: float) -> None:
    """Rotate so a Z measurement measures along cos(t) Z + sin(t) X."""
    if angle != 0.0:
        qc.ry(-angle, qubit)


def build_circuit(a_idx: int, b_idx: int, eve_idx: int | None) -> QuantumCircuit:
    q = QuantumRegister(2, "q")
    c = ClassicalRegister(2, "c")           # c[0]=Alice, c[1]=Bob
    regs = [q, c]
    if eve_idx is not None:
        e = ClassicalRegister(1, "e")
        regs.append(e)
    qc = QuantumCircuit(*regs, name=f"A{a_idx}B{b_idx}E{eve_idx}")

    # Bell pair |Phi+>
    qc.h(q[0])
    qc.cx(q[0], q[1])
    qc.barrier()

    # Intercept-resend eavesdropper on Bob's qubit (mid-circuit measurement)
    if eve_idx is not None:
        th = EVE_ANGLES[eve_idx]
        measure_at(qc, q[1], th)
        qc.measure(q[1], e[0])
        if th != 0.0:
            qc.ry(th, q[1])                 # resend in the basis she measured
        qc.barrier()

    measure_at(qc, q[0], ALICE_ANGLES[a_idx])
    measure_at(qc, q[1], BOB_ANGLES[b_idx])
    qc.measure(q[0], c[0])
    qc.measure(q[1], c[1])
    return qc


# --------------------------------------------------------------------------- #
# Backends
# --------------------------------------------------------------------------- #
def get_backend(mode: str, ibm_backend: str | None):
    """mode: 'ideal' | 'noisy' (fake IBM device) | 'ibm' (real hardware)."""
    if mode == "ideal":
        from qiskit_aer import AerSimulator
        return AerSimulator()
    if mode == "noisy":
        from qiskit_aer import AerSimulator
        from qiskit_ibm_runtime import fake_provider
        name = ibm_backend or "FakeBrisbane"
        fake = getattr(fake_provider, name)()
        return AerSimulator.from_backend(fake)
    if mode == "ibm":
        from qiskit_ibm_runtime import QiskitRuntimeService
        service = QiskitRuntimeService()    # uses saved account; see README
        if ibm_backend:
            return service.backend(ibm_backend)
        return service.least_busy(operational=True, simulator=False, min_num_qubits=2)
    raise ValueError(mode)


def run_groups(circuits: dict, shots: dict, backend) -> dict:
    """Run each grouped circuit with its own shot count, return per-shot bitstrings."""
    from qiskit_ibm_runtime import SamplerV2

    keys = list(circuits)
    tqcs = transpile([circuits[k] for k in keys], backend=backend, optimization_level=1)
    sampler = SamplerV2(mode=backend)
    # Current IBM Runtime requires one shot count per job: run every group at
    # the max and keep only the first shots[k] results of each (extras discarded).
    max_shots = max(shots.values())
    job = sampler.run(tqcs, shots=max_shots)
    print(f"  job id: {job.job_id()}  ({len(tqcs)} circuits x {max_shots} shots)")
    result = job.result()

    out = {}
    for k, pub_res in zip(keys, result):
        n = shots[k]
        c_bits = pub_res.data.c.get_bitstrings()[:n]      # 'BA' (little-endian)
        e_bits = pub_res.data.e.get_bitstrings()[:n] if k[2] is not None else [None] * n
        out[k] = [(int(cb[1]), int(cb[0]), None if eb is None else int(eb))
                  for cb, eb in zip(c_bits, e_bits)]
    return out


# --------------------------------------------------------------------------- #
# Protocol
# --------------------------------------------------------------------------- #
@dataclass
class E91Result:
    rounds: int
    alice_key: list = field(default_factory=list)
    bob_key: list = field(default_factory=list)
    eve_key: list = field(default_factory=list)   # Eve's guess on key rounds
    chsh_S: float = float("nan")
    chsh_counts: dict = field(default_factory=dict)
    qber: float = float("nan")
    sample_size: int = 0
    accepted: bool = False


def run_e91(rounds: int, backend, eve: bool = False, sample_frac: float = 0.25,
            rng: np.random.Generator | None = None) -> E91Result:
    rng = rng or np.random.default_rng(secrets.randbits(64))

    # 1. Random basis choices (these stay private until sifting)
    a_choice = rng.integers(0, 3, rounds)
    b_choice = rng.integers(0, 3, rounds)
    e_choice = rng.integers(0, len(EVE_ANGLES), rounds) if eve else [None] * rounds

    groups = defaultdict(list)
    for i in range(rounds):
        groups[(int(a_choice[i]), int(b_choice[i]),
                None if e_choice[i] is None else int(e_choice[i]))].append(i)

    circuits = {k: build_circuit(*k) for k in groups}
    shots = {k: len(v) for k, v in groups.items()}
    outcomes = run_groups(circuits, shots, backend)

    # Put each shot back into its round
    a_bits = np.zeros(rounds, int)
    b_bits = np.zeros(rounds, int)
    e_bits = np.full(rounds, -1)
    for k, idxs in groups.items():
        for i, (ab, bb, eb) in zip(idxs, outcomes[k]):
            a_bits[i], b_bits[i] = ab, bb
            if eb is not None:
                e_bits[i] = eb

    res = E91Result(rounds=rounds)

    # 2. Sifting (public discussion of bases)
    key_idx = [i for i in range(rounds) if (a_choice[i], b_choice[i]) in KEY_PAIRS]

    # 3. CHSH from the test rounds
    S = 0.0
    for (ai, bi), sign in CHSH_TERMS.items():
        idx = [i for i in range(rounds) if a_choice[i] == ai and b_choice[i] == bi]
        if not idx:
            continue
        # outcome 0 -> +1, 1 -> -1
        prod = [(1 - 2 * a_bits[i]) * (1 - 2 * b_bits[i]) for i in idx]
        E = float(np.mean(prod))
        res.chsh_counts[(ai + 1, bi + 1)] = (len(idx), round(E, 3))
        S += sign * E
    res.chsh_S = S

    # 4. QBER estimate on a sacrificed random sample of the sifted key
    rng.shuffle(key_idx)
    n_sample = max(1, int(len(key_idx) * sample_frac)) if key_idx else 0
    sample, keep = key_idx[:n_sample], sorted(key_idx[n_sample:])
    res.sample_size = n_sample
    if sample:
        res.qber = float(np.mean([a_bits[i] != b_bits[i] for i in sample]))

    res.alice_key = [int(a_bits[i]) for i in keep]
    res.bob_key = [int(b_bits[i]) for i in keep]
    res.eve_key = [int(e_bits[i]) for i in keep] if eve else []

    # 5. Accept / abort
    res.accepted = abs(S) > S_THRESHOLD and res.qber < QBER_THRESHOLD
    return res


# --------------------------------------------------------------------------- #
# Post-processing: error correction (Cascade-style) + privacy amplification
# --------------------------------------------------------------------------- #
def h2(p: float) -> float:
    """Binary entropy."""
    if p <= 0 or p >= 1:
        return 0.0
    return -p * math.log2(p) - (1 - p) * math.log2(1 - p)


def cascade(alice: list[int], bob: list[int], qber: float, rng: np.random.Generator,
            passes: int = 4) -> tuple[list[int], int]:
    """
    Cascade error correction (Brassard & Salvail). Bob fixes his key using
    public parity comparisons with Alice. Each pass shuffles the key and splits
    it into blocks (doubling the size each pass); a block whose parity differs
    gets a binary search that finds and flips one error. When a bit is flipped,
    every block containing it in the other passes is rechecked (the "cascade"),
    which uncovers errors that were hiding in pairs.
    Every revealed parity leaks one bit to Eve; we count them.
    Returns (corrected_bob_key, bits_leaked).
    """
    n = len(alice)
    bob = list(bob)
    leaked = 0
    k = max(4, int(0.73 / max(qber, 0.01)))
    layers = []                                    # per pass: (blocks, block_of_bit)

    def parity(key, idx):
        return sum(key[i] for i in idx) % 2

    def binary_search(idx):
        nonlocal leaked
        while len(idx) > 1:
            half = idx[:len(idx) // 2]
            leaked += 1
            idx = half if parity(alice, half) != parity(bob, half) else idx[len(idx) // 2:]
        return idx[0]

    for p in range(passes):
        order = np.arange(n) if p == 0 else rng.permutation(n)   # shared public shuffle
        blocks = [list(order[s:s + k]) for s in range(0, n, k)]
        where = np.empty(n, dtype=int)
        for b, blk in enumerate(blocks):
            where[blk] = b
        layers.append((blocks, where))

        queue = []
        for b, blk in enumerate(blocks):
            leaked += 1
            if parity(alice, blk) != parity(bob, blk):
                queue.append((p, b))
        while queue:
            lp, b = queue.pop()
            blk = layers[lp][0][b]
            if parity(alice, blk) == parity(bob, blk):   # already fixed; parity known, no leak
                continue
            j = binary_search(blk)
            bob[j] ^= 1
            for q, (_, wh) in enumerate(layers):
                if q != lp:
                    queue.append((q, int(wh[j])))
        k *= 2
    return bob, leaked


def verify_keys(alice: list[int], bob: list[int], rng: np.random.Generator,
                checks: int = 20) -> tuple[bool, int]:
    """Compare parities of random subsets (a universal hash). Leaks `checks` bits."""
    n = len(alice)
    for _ in range(checks):
        mask = rng.integers(0, 2, n)
        if (np.dot(mask, alice) % 2) != (np.dot(mask, bob) % 2):
            return False, checks
    return True, checks


def privacy_amplify(key: list[int], out_len: int, seed_bits: np.ndarray) -> list[int]:
    """Toeplitz-matrix hashing: compresses the key so Eve's partial info -> ~0."""
    n = len(key)
    if out_len <= 0:
        return []
    # Toeplitz T[i, j] = seed[i - j + n - 1]
    i = np.arange(out_len)[:, None]
    j = np.arange(n)[None, :]
    T = seed_bits[i - j + n - 1]
    return list((T @ np.array(key)) % 2)


def post_process(res: "E91Result", rng: np.random.Generator, margin: int = 10) -> dict:
    """Run EC + verification + PA. Returns dict with final keys and accounting."""
    q = max(res.qber, 0.01)
    bob_corr, leak_ec = cascade(res.alice_key, res.bob_key, q, rng)
    ok, leak_ver = verify_keys(res.alice_key, bob_corr, rng)
    n = len(res.alice_key)
    # Secure length estimate (asymptotic, Devetak-Winter style): n(1 - h(Q)) - leakage
    final_len = int(n * (1 - h2(q)) - leak_ec - leak_ver - margin)
    seed = rng.integers(0, 2, n + max(final_len, 0) - 1) if final_len > 0 else None
    a_final = privacy_amplify(res.alice_key, final_len, seed) if ok and seed is not None else []
    b_final = privacy_amplify(bob_corr, final_len, seed) if ok and seed is not None else []
    return dict(verified=ok, sifted=n, leak_ec=leak_ec, leak_verify=leak_ver,
                final_len=max(final_len, 0) if ok else 0,
                residual_errors=sum(x != y for x, y in zip(res.alice_key, bob_corr)),
                alice=a_final, bob=b_final)


# --------------------------------------------------------------------------- #
# One-time pad
# --------------------------------------------------------------------------- #
def text_to_bits(s: str) -> list[int]:
    return [int(b) for byte in s.encode() for b in f"{byte:08b}"]


def bits_to_text(bits: list[int]) -> str:
    data = bytes(int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8))
    return data.decode(errors="replace")


def xor(a: list[int], b: list[int]) -> list[int]:
    return [x ^ y for x, y in zip(a, b)]


def rounds_needed(message: str, sample_frac: float, expected_qber: float = 0.05,
                  margin: float = 2.2) -> int:
    # P(key round) = 2/9; (1 - sample_frac) survive QBER estimation;
    # then EC + PA keep roughly 1 - 2.2*h(Q) of what's left (plus a fixed overhead).
    bits = len(message.encode()) * 8 + 40
    keep = (2 / 9) * (1 - sample_frac) * max(0.15, 1 - 2.2 * h2(expected_qber))
    return math.ceil(bits / keep * margin)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main():
    p = argparse.ArgumentParser(description="E91 QKD with Qiskit")
    p.add_argument("--message", default="HI")
    p.add_argument("--rounds", type=int, help="Bell pairs to use (default: enough for message)")
    p.add_argument("--mode", choices=["ideal", "noisy", "ibm"], default="ideal")
    p.add_argument("--backend", help="IBM backend name, or Fake* name for --mode noisy")
    p.add_argument("--eve", action="store_true", help="simulate an intercept-resend eavesdropper")
    p.add_argument("--sample-frac", type=float, default=0.25)
    p.add_argument("--seed", type=int)
    p.add_argument("--json", help="save results as JSON (e.g. docs/results/latest.json)")
    args = p.parse_args()

    if args.mode == "ibm" and args.eve:
        print("note: Eve uses mid-circuit measurement; supported on most IBM devices but slower.")

    rounds = args.rounds or rounds_needed(args.message, args.sample_frac)
    rng = np.random.default_rng(args.seed) if args.seed is not None else None
    backend = get_backend(args.mode, args.backend)
    print(f"E91 | mode={args.mode} backend={backend.name} rounds={rounds} eve={args.eve}")

    r = run_e91(rounds, backend, eve=args.eve, sample_frac=args.sample_frac, rng=rng)

    print("\nCHSH test rounds  (pair: n, E)")
    for k, v in sorted(r.chsh_counts.items()):
        print(f"  a{k[0]} b{k[1]}: n={v[0]:5d}  E={v[1]:+.3f}")
    print(f"  S = {r.chsh_S:+.3f}   (quantum ideal 2.828, classical bound 2)")
    print(f"QBER (sample of {r.sample_size}) = {r.qber:.3%}")
    print(f"Final key length = {len(r.alice_key)} bits")
    mismatches = sum(x != y for x, y in zip(r.alice_key, r.bob_key))
    print(f"Alice/Bob key mismatches (oracle view) = {mismatches}")
    if r.eve_key:
        eve_agree = np.mean([x == y for x, y in zip(r.alice_key, r.eve_key)])
        print(f"Eve agrees with Alice on {eve_agree:.1%} of key bits")

    print("\nVERDICT:", "ACCEPT key" if r.accepted else "ABORT — possible eavesdropper or too much noise")

    pp, cipher, decrypted, note = None, None, None, ""
    m_bits = text_to_bits(args.message)
    if r.accepted:
        pp_rng = rng or np.random.default_rng(secrets.randbits(64))
        pp = post_process(r, pp_rng)
        print("\nPost-processing")
        print(f"  sifted key           : {pp['sifted']} bits")
        print(f"  leaked by Cascade EC : {pp['leak_ec']} bits")
        print(f"  leaked by verify     : {pp['leak_verify']} bits")
        print(f"  residual errors      : {pp['residual_errors']}  (verified={pp['verified']})")
        print(f"  final secret key     : {pp['final_len']} bits (after privacy amplification)")
        if not pp["verified"]:
            note = "Error correction failed verification — abort."
        elif pp["final_len"] < len(m_bits):
            note = f"Key too short ({pp['final_len']} < {len(m_bits)} bits). Increase --rounds."
        else:
            cipher = xor(m_bits, pp["alice"])
            decrypted = bits_to_text(xor(cipher, pp["bob"]))
            print(f"\nMessage   : {args.message!r}")
            print(f"Ciphertext: {''.join(map(str, cipher))}")
            print(f"Bob reads : {decrypted!r}")
    if note:
        print(note)

    if args.json:
        save_json(args.json, dict(
            timestamp=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            mode=args.mode, backend=backend.name, eve=args.eve, rounds=rounds,
            message=args.message, chsh_S=round(r.chsh_S, 4), qber=round(r.qber, 4),
            chsh=[dict(pair=f"a{k[0]}b{k[1]}", n=v[0], E=v[1],
                       ideal=round(math.cos(ALICE_ANGLES[k[0] - 1] - BOB_ANGLES[k[1] - 1]), 4))
                  for k, v in sorted(r.chsh_counts.items())],
            sifted=len(r.alice_key) + r.sample_size, sample=r.sample_size,
            after_check=len(r.alice_key), accepted=r.accepted,
            leak_ec=pp["leak_ec"] if pp else None,
            residual_errors=pp["residual_errors"] if pp else None,
            final_key=pp["final_len"] if pp else 0,
            ciphertext="".join(map(str, cipher)) if cipher else None,
            decrypted=decrypted, note=note,
        ))


def save_json(path: str, record: dict, keep: int = 50) -> None:
    """Write latest run to <path> and append it to history.json beside it."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(record, indent=2))
    hist_path = out.parent / "history.json"
    history = json.loads(hist_path.read_text()) if hist_path.exists() else []
    history = ([record] + history)[:keep]
    hist_path.write_text(json.dumps(history, indent=2))
    print(f"\nSaved results to {out} and {hist_path}")

if __name__ == "__main__":
    main()
