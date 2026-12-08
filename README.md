# Quantum E91 QKD

E91 quantum key distribution in Qiskit, with a Streamlit dashboard.

An entanglement-based QKD protocol: Alice and Bob share Bell pairs, measure at
random angles, keep the rounds where their angles match as a secret key, and
use a CHSH Bell test to detect eavesdroppers. The key then encrypts a message
with a one-time pad.

## Setup

```bash
pip install -r requirements.txt
```

![Dashboard](docs/dashboard.png)

## Live page (GitHub Pages)

**https://brendin10.github.io/QuantumEncryption/**

The page has two parts:

- **Try it**: runs the E91 protocol in your browser with the exact quantum
  probabilities for a Bell pair. You can set the message, the number of pairs,
  the hardware noise level, and whether Eve is listening. It uses the same
  sifting, Bell test, Cascade error correction, privacy amplification and
  one-time pad as `e91.py`.
- **Real Qiskit runs**: results from the GitHub Action below, read from
  `docs/results/history.json`.

One-time setup: **Settings → Pages → Build and deployment → Source: Deploy
from a branch → Branch: `main`, folder: `/docs` → Save.** The site is live a
minute or two later.

## Running real Qiskit from GitHub (Actions)

**Actions → Run E91 protocol → Run workflow**, then choose the message, where
to run (`ideal`, `noisy` IBM noise model, or `ibm` real hardware), and whether
Eve is listening. The Action runs `e91.py`, commits the result to
`docs/results/`, and the Pages site shows it after it redeploys (about a
minute).

For `ibm` mode, add two repository secrets once under **Settings → Secrets
and variables → Actions → New repository secret**:

| Name | Value |
|---|---|
| `IBM_QUANTUM_TOKEN` | Your IBM Quantum API key |
| `IBM_QUANTUM_INSTANCE` | Your instance CRN |

The key stays in GitHub's secret store. It never appears on the page or in
the repo.

To save a run from your own computer to the page:

```bash
python e91.py --message "HI" --mode noisy --json docs/results/latest.json
```

## Dashboard (local)

```bash
streamlit run dashboard.py
```

Opens in your browser. Choose the message, the backend (ideal, IBM noise
model or real IBM hardware) and whether Eve is listening, then press
**Run protocol**. It shows the Bell score, error rate, a Bell-test chart
against the quantum ideal, how many qubits survive each stage, and the
encrypted and decrypted message.

## Command line


```bash
# Ideal simulator
python e91.py --message "HELLO BOB"

# Add an intercept-resend eavesdropper (should ABORT)
python e91.py --message "HELLO BOB" --eve

# Simulator with a realistic IBM device noise model
python e91.py --message "HELLO BOB" --mode noisy                      # FakeBrisbane
python e91.py --message "HELLO BOB" --mode noisy --backend FakeTorino

# Real IBM hardware (see below)
python e91.py --message "HI" --mode ibm
python e91.py --message "HI" --mode ibm --backend ibm_brisbane
```

Options: `--rounds N` (number of Bell pairs; default is sized to the message),
`--sample-frac` (share of key bits sacrificed to estimate the error rate,
default 0.25), `--seed` (reproducible runs).

## Running on IBM Quantum

1. Create a free account at https://quantum.cloud.ibm.com and copy your API key
   and instance CRN.
2. Save it once:

```python
from qiskit_ibm_runtime import QiskitRuntimeService
QiskitRuntimeService.save_account(
    channel="ibm_quantum_platform",
    token="YOUR_API_KEY",
    instance="YOUR_INSTANCE_CRN",
    set_as_default=True,
)
```

3. Run with `--mode ibm`. The script picks the least busy device unless you
   pass `--backend`. The free plan has a monthly time limit (about 10 min).
   One run is 9 circuits in a single job, so it uses only a few seconds.

## Protocol summary

| Step | What happens |
|---|---|
| Source | N copies of (|00> + |11>)/sqrt2 |
| Measure | Alice angle in {0, pi/4, pi/2}; Bob in {pi/4, pi/2, 3pi/4} |
| Sift | Matching angles (2/9 of rounds) become the raw key |
| CHSH | (a1,a3) x (b1,b3) give S; need S > 2 (ideal 2.83) |
| QBER | Sacrifice 25% of the raw key; need < 11% |
| Error correction | Cascade (parity checks, binary search, backtracking) |
| Verify | 20 random-subset parity checks |
| Privacy amplification | Toeplitz hashing down to n(1 - h(Q)) - leaked bits |
| Encrypt | Message XOR final key |

## Known limitations (research roadmap)

- Alice and Bob live in the same circuit on one chip, so this models the
  protocol and its noise. It is not communication between two places.
- Key length uses asymptotic formulas. Real security proofs need finite-key
  analysis, which matters a lot at these small sizes.
- Cascade uses the classic 4-pass version. Newer variants and LDPC codes
  leak fewer bits.
- Results depend on which physical qubits the transpiler picks. Choosing the
  best-calibrated qubit pair should lower the error rate.
