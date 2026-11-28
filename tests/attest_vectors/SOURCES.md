# Real attestation test vectors (public, committed upstream)

| File | Source |
|---|---|
| snp_google_report.bin, snp_google_vcek.der | github.com/google/go-sev-guest verify/testdata (Apache-2.0) |
| snp_trustee_report.bin, snp_trustee_vcek.der | github.com/confidential-containers/trustee deps/verifier/test_data/snp (Apache-2.0) |
| tdx_quote*.bin, tdx_quote*_collateral.json | github.com/Phala-Network/dcap-qvl sample/ (MIT) |
| nv_hopper_report.txt, nv_hopper_certchain.txt, nv_device_root.pem | github.com/NVIDIA/nvtrust local_gpu_verifier (BSD-3-Clause) |

AMD ARK/ASK chains in gpuproof/attest/roots/ were downloaded from https://kdsintf.amd.com/vcek/v1/{Milan,Genoa,Turin}/cert_chain.
