# Sandbox image for testing GPUProof network policies. Python + nftables, nothing else.
FROM python:3.12-alpine
RUN apk add --no-cache nftables iputils
COPY probe.py /nt/probe.py
