import pytest

from gpuproof.ingest import IngestError, to_record
from gpuproof.synth import render_for_model

CSV = """timestamp, name, uuid, temperature.gpu, power.draw [W], power.limit [W], utilization.gpu [%], clocks_throttle_reasons.hw_thermal_slowdown, clocks_throttle_reasons.sw_power_cap, ecc.errors.corrected.volatile.total, ecc.errors.uncorrected.volatile.total, pcie.link.width.current
2026/11/28 10:00:00.000, Tesla T4, GPU-abc, 45, 30.10 W, 70.00 W, 10 %, Not Active, Not Active, 0, 0, 16
2026/11/28 10:01:00.000, Tesla T4, GPU-abc, 71, 68.50 W, 70.00 W, 99 %, Not Active, Active, 2, 0, 16
2026/11/28 10:02:00.000, Tesla T4, GPU-abc, 74, 69.90 W, 70.00 W, 100 %, Active, Active, 3, 0, 8
2026/11/29 09:00:00.000, Tesla T4, GPU-abc, 40, [N/A], 70.00 W, 0 %, Not Active, Not Active, 3, 0, 16
"""
KW = dict(owner_ref="owner-u1", age_months=10, power_on_hours=3000, sla_id="STD-24",
          sla_text="warranty 24 months", buy_usd=900, rent_per_hr=0.2, region="TX")


def test_real_record():
    g = to_record(CSV, **KW)
    assert g["synthetic"] is False and g["model"] == "Tesla T4" and len(g["days"]) == 2
    d1 = g["days"][0]
    assert d1["temp_max"] == 74 and d1["thr_power_min"] == 2 and d1["thr_thermal_min"] == 1
    assert d1["ecc_corr"] == 3 and d1["pcie_width"] == 8
    assert "remapped_rows" in g["not_measured"] and "GPU-abc" not in str(g)
    assert "Not measured" in render_for_model(g)


def test_rejects_junk():
    with pytest.raises(IngestError):
        to_record("hello,world\n1,2\n", **KW)


# ---- generic ingester ----
from gpuproof.ingest import formats, ingest, parse_any

M = dict(age_months=10, power_on_hours=3000, sla_id="STD-24", sla_text="warranty 24 months",
         buy_usd=900, rent_per_hr=0.2, region="TX")

DCGM = """# TIME 2026-11-28T10:00:00Z
DCGM_FI_DEV_GPU_TEMP{gpu="0",UUID="GPU-x",modelName="NVIDIA A100-SXM4-80GB"} 61
DCGM_FI_DEV_POWER_USAGE{gpu="0",UUID="GPU-x",modelName="NVIDIA A100-SXM4-80GB"} 310.5
DCGM_FI_DEV_ECC_DBE_VOL_TOTAL{gpu="0",UUID="GPU-x"} 0
DCGM_FI_DEV_CLOCK_THROTTLE_REASONS{gpu="0",UUID="GPU-x"} 0
# TIME 2026-11-28T10:01:00Z
DCGM_FI_DEV_GPU_TEMP{gpu="0",UUID="GPU-x",modelName="NVIDIA A100-SXM4-80GB"} 93
DCGM_FI_DEV_POWER_USAGE{gpu="0",UUID="GPU-x"} 399
DCGM_FI_DEV_ECC_DBE_VOL_TOTAL{gpu="0",UUID="GPU-x"} 2
DCGM_FI_DEV_CLOCK_THROTTLE_REASONS{gpu="0",UUID="GPU-x"} 64
DCGM_FI_DEV_XID_ERRORS{gpu="0",UUID="GPU-x"} 48
"""

KERNEL = """2026-11-28T10:00:30+0000 host kernel: NVRM: Xid (PCI:0000:3b:00): 79, pid=1234, GPU has fallen off the bus.
2026-11-28T10:00:31+0000 host kernel: eth0: link up
"""

SFLOWTOOL = """startDatagram =================================
unixSecondsUTC 1795860000
agent 10.0.0.5
startSample ----------------------
nvml_device_count 2
nvml_gpu_mS 1000
nvml_energy_mJ 0
nvml_temperature_C 50
endSample
endDatagram =================================
startDatagram =================================
unixSecondsUTC 1795860060
agent 10.0.0.5
startSample ----------------------
nvml_device_count 2
nvml_gpu_mS 61000
nvml_energy_mJ 18000000
nvml_temperature_C 70
nvml_ecc_errors 3
endSample
endDatagram =================================
"""

RT = '{"time":"2026-11-28T10:00:00Z","metrics":[{"agent":"10.0.0.9","metricName":"nvml_temperature","metricValue":55},{"agent":"10.0.0.9","metricName":"nvml_gpu_utilization","metricValue":80},{"agent":"10.0.0.9","metricName":"nvml_power","metricValue":250}]}\n'

JL = '{"time":"2026-11-28T10:00:00Z","gpu":"0","name":"RTX 4090","temp_c":60,"power_w":300}\n{"time":"2026-11-28T10:05:00Z","gpu":"0","xid":79}\n'


def test_detects_every_format():
    assert {f["name"] for f in formats()} >= {"nvidia-smi-csv", "dcgm-exporter", "kernel-xid", "sflow", "jsonl"}
    for text, fmt in ((CSV, "nvidia-smi-csv"), (DCGM, "dcgm-exporter"), (KERNEL, "kernel-xid"),
                      (SFLOWTOOL, "sflow"), (RT, "sflow"), (JL, "jsonl")):
        assert parse_any(text).fmt == fmt


def test_dcgm_record():
    g = ingest([DCGM], owner_ref="o", **M)[0]
    d = g["days"][0]
    assert g["model"].startswith("NVIDIA A100") and d["temp_max"] == 93 and d["ecc_uncorr"] == 2
    assert d["thr_thermal_min"] == 1 and g["events"][0]["msg"].startswith("NVRM: Xid 48")


def test_merge_telemetry_with_kernel_log():
    g = ingest([CSV, KERNEL], owner_ref="o", **M)[0]
    assert any("Xid 79" in e["msg"] for e in g["events"]) and "+" in g["source"]


def test_sflowtool_derives_util_and_power():
    g = ingest([SFLOWTOOL], owner_ref="o", **M)[0]
    d = g["days"][0]
    assert d["util"] == 50  # (60000 ms busy / (60000 ms * 2 devices)) averaged with no-value first sample
    assert d["power_avg"] == 300 and "ecc_uncorr" in g["not_measured"]
    assert "per host" in " ".join(g["warnings"])


def test_sflow_rt_and_jsonl():
    assert ingest([RT], owner_ref="o", **M)[0]["days"][0]["power_avg"] == 250
    g = ingest([JL], owner_ref="o", **M)[0]
    assert g["model"] == "RTX 4090" and "Xid 79" in g["events"][0]["msg"]


def test_xid_alone_is_rejected():
    with pytest.raises(IngestError):
        ingest([KERNEL], owner_ref="o", **M)
