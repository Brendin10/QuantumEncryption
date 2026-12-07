"""
Simple E91 dashboard.  Run with:  streamlit run dashboard.py
"""
import math

import numpy as np
import pandas as pd
import streamlit as st

import e91

st.set_page_config(page_title="E91 Quantum Key Distribution", layout="wide")
st.title("E91 Quantum Key Distribution")
st.caption("Entangled pairs → random measurement angles → Bell test → secret key → encrypted message")

# ---------------- Sidebar controls ----------------
with st.sidebar:
    st.header("Settings")
    message = st.text_input("Message", "HELLO BOB")
    mode = st.selectbox("Backend", ["ideal", "noisy", "ibm"],
                        format_func={"ideal": "Ideal simulator",
                                     "noisy": "Simulator + IBM noise model",
                                     "ibm": "Real IBM hardware"}.get)
    backend_name = None
    if mode == "noisy":
        backend_name = st.selectbox("Noise model", ["FakeBrisbane", "FakeTorino", "FakeSherbrooke", "FakeKyiv"])
    elif mode == "ibm":
        backend_name = st.text_input("IBM backend (blank = least busy)", "") or None
    eve = st.toggle("Eavesdropper (Eve)", False)
    auto = e91.rounds_needed(message, 0.25)
    rounds = st.number_input("Bell pairs", min_value=100, max_value=50000, value=auto, step=100)
    seed = st.number_input("Seed (0 = random)", min_value=0, value=0)
    run = st.button("Run protocol", type="primary", use_container_width=True)

if mode == "ibm":
    st.info("Real-hardware runs queue on IBM Quantum and use your plan's time. "
            "Save your account first (see README).")

if not run and "result" not in st.session_state:
    st.write("Pick settings on the left and press **Run protocol**.")
    st.stop()

# ---------------- Run ----------------
if run:
    rng = np.random.default_rng(int(seed)) if seed else np.random.default_rng()
    with st.spinner("Running circuits…"):
        backend = e91.get_backend(mode, backend_name)
        res = e91.run_e91(int(rounds), backend, eve=eve, rng=rng)
        pp = e91.post_process(res, rng) if res.accepted else None
    st.session_state.result = dict(res=res, pp=pp, message=message, backend=backend.name, eve=eve)

data = st.session_state.result
res, pp = data["res"], data["pp"]

# ---------------- Headline metrics ----------------
c1, c2, c3, c4 = st.columns(4)
c1.metric("Bell score S", f"{res.chsh_S:.3f}", help="Needs > 2. Quantum ideal is 2.828.")
c2.metric("Error rate (QBER)", f"{res.qber:.1%}", help="Needs < 11%.")
c3.metric("Final secret key", f"{pp['final_len'] if pp else 0} bits")
c4.metric("Verdict", "ACCEPT" if res.accepted else "ABORT")

if res.accepted:
    st.success(f"No eavesdropper detected on **{data['backend']}**. Key accepted.")
else:
    reason = []
    if abs(res.chsh_S) <= e91.S_THRESHOLD:
        reason.append("Bell score is not above 2")
    if res.qber >= e91.QBER_THRESHOLD:
        reason.append("error rate is above 11%")
    st.error("Key rejected: " + " and ".join(reason) +
             (". Eve was listening." if data["eve"] else ". Likely hardware noise."))

left, right = st.columns(2)

# ---------------- Bell test chart ----------------
with left:
    st.subheader("Bell test correlations")
    rows = []
    for (ai, bi), (n, E) in sorted(res.chsh_counts.items()):
        ideal = math.cos(e91.ALICE_ANGLES[ai - 1] - e91.BOB_ANGLES[bi - 1])
        rows.append({"pair": f"a{ai} · b{bi}", "Measured": E, "Quantum ideal": ideal})
    df = pd.DataFrame(rows).set_index("pair")
    st.bar_chart(df, stack=False, height=300)
    st.caption("Each bar is how strongly Alice's and Bob's results agree (+1) or disagree (−1) "
               "for one pair of angles. Eve or noise pulls the bars toward 0.")

# ---------------- Key funnel ----------------
with right:
    st.subheader("Where the qubits go")
    sifted = len(res.alice_key) + res.sample_size
    funnel = pd.DataFrame({
        "stage": ["1. Bell pairs", "2. Matching angles", "3. After error check",
                  "4. Final secret key"],
        "bits": [res.rounds, sifted, len(res.alice_key), pp["final_len"] if pp else 0],
    }).set_index("stage")
    st.bar_chart(funnel, horizontal=True, height=300)
    st.caption("Only about 2 in 9 pairs have matching angles. Some bits are spent on "
               "checking for errors, and privacy amplification shrinks the rest.")

# ---------------- Message ----------------
st.subheader("Message")
m_bits = e91.text_to_bits(data["message"])
if pp and pp["verified"] and pp["final_len"] >= len(m_bits):
    cipher = e91.xor(m_bits, pp["alice"])
    decrypted = e91.bits_to_text(e91.xor(cipher, pp["bob"]))
    a, b, c = st.columns(3)
    a.text_area("Alice sends", data["message"], disabled=True)
    b.text_area("Ciphertext on the wire", "".join(map(str, cipher)), disabled=True)
    c.text_area("Bob reads", decrypted, disabled=True)
elif pp:
    st.warning(f"Key has {pp['final_len']} bits but the message needs {len(m_bits)}. "
               "Increase Bell pairs.")
else:
    st.write("No key, so the message was not sent.")

# ---------------- Details ----------------
with st.expander("Details"):
    st.write({
        "backend": data["backend"],
        "Bell pairs": res.rounds,
        "error-check sample": res.sample_size,
        "bits leaked by error correction": pp["leak_ec"] if pp else None,
        "residual errors after correction": pp["residual_errors"] if pp else None,
    })
