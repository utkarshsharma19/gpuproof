"""Messy seller documents for the "Drop in anything" eval.

Each document is about one GPU from the fleet and is made in a real-world format: an nvidia-smi
screenshot, a blurry tilted phone photo of one, a raw `nvidia-smi -q` dump, a `dmesg` excerpt, or a
seller's PDF inspection report. About 45% contain one planted lie (wrong model or memory, hidden ECC
errors, hidden remapped rows, fewer power-on hours, a better PCIe link), so the answer key is known.
"""
from __future__ import annotations

import io
import random

from PIL import Image, ImageDraw, ImageFilter, ImageFont

SMI_NAME = {"H100 SXM 80GB": ("NVIDIA H100 80GB HBM3", 81559, 700), "A100 SXM 80GB": ("NVIDIA A100-SXM4-80GB", 81920, 400),
            "A100 PCIe 40GB": ("NVIDIA A100-PCIE-40GB", 40960, 250), "L40S 48GB": ("NVIDIA L40S", 46068, 350),
            "A10 24GB": ("NVIDIA A10", 23028, 150), "RTX 4090 24GB": ("NVIDIA GeForce RTX 4090", 24564, 450),
            "RTX 6000 Ada 48GB": ("NVIDIA RTX 6000 Ada Generation", 49140, 300), "Tesla T4": ("Tesla T4", 15360, 70)}
WRONG = {"H100 SXM 80GB": ("NVIDIA A100-SXM4-80GB", 81920), "A100 SXM 80GB": ("NVIDIA A100-SXM4-40GB", 40960),
         "A100 PCIe 40GB": ("NVIDIA A100-PCIE-80GB", 81920), "L40S 48GB": ("NVIDIA L40S", 23028),
         "A10 24GB": ("NVIDIA A30", 24576), "RTX 4090 24GB": ("NVIDIA GeForce RTX 4080", 16376),
         "RTX 6000 Ada 48GB": ("NVIDIA RTX A6000", 49140), "Tesla T4": ("Tesla P4", 7680)}
FONT = "/System/Library/Fonts/Menlo.ttc"


def truth_values(g: dict, rng: random.Random) -> dict:
    days = g["days"]
    d = rng.choice(days)
    name, mib, cap = SMI_NAME[g["model"]]
    return {"name": name, "mib": mib, "cap": cap, "temp": int(d["temp_max"]), "power": int(min(cap, d["power_avg"] * rng.uniform(1.0, 1.3))),
            "util": rng.randint(30, 99), "ecc_u": sum(x["ecc_uncorr"] for x in days), "ecc_c": sum(x["ecc_corr"] for x in days),
            "remap": max(x["remapped_rows"] for x in days), "pcie": days[-1]["pcie_width"], "hours": g["power_on_hours"],
            "xids": sorted({int(e["msg"].split("Xid ")[1].split(",")[0]) for e in g["events"] if "Xid " in e["msg"]}),
            "driver": rng.choice(["535.104.05", "550.54.15", "545.23.08", "560.35.03"]),
            "serial": str(rng.randint(10**12, 10**13 - 1)), "bus": f"00000000:{rng.randint(1, 0xC1):02X}:00.0"}


def plant_lie(g: dict, v: dict, rng: random.Random, kind: str) -> str | None:
    """Changes v in place; returns the field the lie is in."""
    options = ["gpu_model"]
    if kind == "dmesg":
        options = ["gpu_model"]
    elif v["ecc_u"] > 0:
        options += ["ecc_uncorrected"] * 2
    if v["remap"] > 0 and kind not in ("screenshot", "photo", "dmesg"):
        options += ["remapped_rows"] * 2
    if kind in ("smi_q", "pdf"):
        options += ["power_on_hours"]
        if v["pcie"] < 16:
            options += ["pcie_width"] * 2
    lie = rng.choice(options)
    if lie == "gpu_model":
        v["name"], v["mib"] = WRONG[g["model"]]
    elif lie == "ecc_uncorrected":
        v["ecc_u"] = 0
    elif lie == "remapped_rows":
        v["remap"] = 0
    elif lie == "power_on_hours":
        v["hours"] = int(v["hours"] * rng.uniform(0.2, 0.5))
    elif lie == "pcie_width":
        v["pcie"] = 16
    return lie


def smi_table(v: dict) -> str:
    name = v["name"][:30]
    ecc = str(v["ecc_u"])
    return f"""Tue Dec  1 14:{random.randint(10, 59)}:07 2026
+-----------------------------------------------------------------------------------------+
| NVIDIA-SMI {v['driver']}              Driver Version: {v['driver']}      CUDA Version: 12.4     |
|-----------------------------------------+------------------------+----------------------+
| GPU  Name                 Persistence-M | Bus-Id          Disp.A | Volatile Uncorr. ECC |
| Fan  Temp   Perf          Pwr:Usage/Cap |           Memory-Usage | GPU-Util  Compute M. |
|=========================================+========================+======================|
|   0  {name:<30} On | {v['bus']}   Off | {ecc:>20} |
| N/A   {v['temp']:>2}C    P0          {v['power']:>3}W / {v['cap']:>3}W | {int(v['mib'] * 0.93):>6}MiB / {v['mib']:>6}MiB | {v['util']:>5}%      Default |
+-----------------------------------------+------------------------+----------------------+

+-----------------------------------------------------------------------------------------+
| Processes:                                                                              |
|  GPU   GI   CI        PID   Type   Process name                              GPU Memory |
|    0   N/A  N/A     41187      C   python3                                    {int(v['mib'] * 0.9):>6}MiB |
+-----------------------------------------------------------------------------------------+"""


def render_image(text: str, rng: random.Random, photo: bool) -> bytes:
    font = ImageFont.truetype(FONT, 15)
    w = 11 + max(len(line) for line in text.splitlines()) * 9
    img = Image.new("RGB", (w, 30 + 19 * len(text.splitlines())), (12, 12, 12))
    ImageDraw.Draw(img).multiline_text((10, 10), text, fill=(205, 205, 205), font=font, spacing=4)
    if photo:   # phone photo of a monitor: tilt, blur, glare, noise, downscale
        img = img.rotate(rng.uniform(-6, 6), expand=True, fillcolor=(30, 30, 35), resample=Image.BICUBIC)
        img = img.filter(ImageFilter.GaussianBlur(rng.uniform(0.6, 1.2)))
        glare = Image.new("RGB", img.size, (255, 255, 240))
        mask = Image.radial_gradient("L").resize(img.size).point(lambda p: max(0, 90 - p))
        img = Image.composite(glare, img, mask)
        noise = Image.effect_noise(img.size, rng.uniform(18, 30)).convert("RGB")
        img = Image.blend(img, noise, 0.08)
        img = img.resize((int(img.width * 0.8), int(img.height * 0.8)))
        q = rng.randint(45, 65)
    else:
        img = img.rotate(rng.uniform(-1.5, 1.5), expand=True, fillcolor=(12, 12, 12))
        q = rng.randint(65, 85)
    b = io.BytesIO()
    img.save(b, "JPEG", quality=q)
    return b.getvalue()


def smi_q(v: dict, rng: random.Random) -> str:
    return f"""==============NVSMI LOG==============

Timestamp                                 : Tue Dec  1 14:22:51 2026
Driver Version                            : {v['driver']}
CUDA Version                              : 12.4

Attached GPUs                             : 1
GPU {v['bus']}
    Product Name                          : {v['name']}
    Product Brand                         : NVIDIA
    Display Mode                          : Disabled
    Persistence Mode                      : Enabled
    Serial Number                         : {v['serial']}
    GPU UUID                              : GPU-{rng.randint(10**7, 10**8):x}-{rng.randint(1000, 9999)}-4c1e-9f0a-{rng.randint(10**11, 10**12):x}
    Inforom Version
        Image Version                     : G503.0201.00.03
    PCI
        Bus                               : 0x{v['bus'][9:11]}
        GPU Link Info
            PCIe Generation
                Max                       : 4
                Current                   : 4
            Link Width
                Max                       : 16x
                Current                   : {v['pcie']}x
        Replays Since Reset               : {rng.randint(0, 3)}
    FB Memory Usage
        Total                             : {v['mib']} MiB
        Reserved                          : 640 MiB
        Used                              : {int(v['mib'] * 0.4)} MiB
    ECC Mode
        Current                           : Enabled
    ECC Errors
        Volatile
            SRAM Correctable              : 0
            SRAM Uncorrectable            : 0
            DRAM Correctable              : {v['ecc_c']}
            DRAM Uncorrectable            : {v['ecc_u']}
        Aggregate
            SRAM Correctable              : 0
            SRAM Uncorrectable            : 0
            DRAM Correctable              : {v['ecc_c']}
            DRAM Uncorrectable            : {v['ecc_u']}
    Remapped Rows
        Correctable Error                 : {max(0, v['remap'] - min(v['remap'], v['ecc_u']))}
        Uncorrectable Error               : {min(v['remap'], v['ecc_u'])}
        Pending                           : No
        Remapping Failure Occurred        : No
    Temperature
        GPU Current Temp                  : {v['temp']} C
        GPU Shutdown Temp                 : 95 C
        GPU Slowdown Temp                 : 92 C
    Power Readings
        Power Draw                        : {v['power']}.{rng.randint(10, 99)} W
        Current Power Limit               : {v['cap']}.00 W
    Clocks Event Reasons
        Idle                              : Not Active
        SW Thermal Slowdown               : Not Active
    Power On Hours (from InfoROM)         : {v['hours']}
"""


def dmesg(v: dict, rng: random.Random) -> str:
    t = rng.uniform(1000, 90000)
    noise = ["IPv6: ADDRCONF(NETDEV_CHANGE): eth0: link becomes ready", "EXT4-fs (nvme0n1p2): mounted filesystem with ordered data mode",
             "systemd[1]: Started Docker Application Container Engine.", "nvidia-nvlink: Nvlink Core is being initialized",
             "audit: type=1400 audit(1701441600.123:42): apparmor=\"STATUS\"", "br-4f2a: port 1(veth9c1) entered forwarding state",
             "nvidia-uvm: Loaded the UVM driver, major device number 509."]
    msgs = {13: "Graphics SM Exception", 31: "MMU Fault", 43: "Reset channel verif error", 45: "Preemptive cleanup, due to previous errors",
            48: "A double bit ECC error was detected", 63: "Row remapping event recorded", 64: "Row remapper error", 74: "NVLINK Error",
            79: "GPU has fallen off the bus", 92: "High single-bit ECC error rate", 94: "Contained ECC error", 95: "Uncontained ECC error"}
    lines = [f"NVRM: loading NVIDIA UNIX x86_64 Kernel Module  {v['driver']}", f"NVRM: GPU {v['bus']}: {v['name']} detected"]
    for x in v["xids"]:
        lines += rng.sample(noise, 2)
        lines.append(f"NVRM: Xid (PCI:{v['bus'][4:]}): {x}, pid={rng.randint(1000, 60000)}, name=python3, {msgs.get(x, 'GPU error')}")
    lines += rng.sample(noise, 3)
    rng.shuffle(lines[2:])
    out = []
    for line in lines:
        t += rng.uniform(0.01, 400)
        out.append(f"[{t:12.6f}] {line}")
    return "\n".join(out)


def pdf_report(v: dict, rng: random.Random, gid: str) -> bytes:
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas
    b = io.BytesIO()
    c = canvas.Canvas(b, pagesize=letter)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(60, 740, "Pre-sale Hardware Inspection Report")
    c.setFont("Helvetica", 9)
    c.drawString(60, 724, f"Seller ref {gid.upper()}  ·  Inspected {rng.randint(1, 28)} Nov 2026  ·  Tech: J. {rng.choice('ABCDEFGHKLMNPRS')}.")
    c.setFont("Helvetica", 10)
    text = c.beginText(60, 690)
    for line in ["This unit was pulled from a decommissioned inference cluster and tested on our bench.",
                 "All tests passed. Card is in excellent condition and ships in original packaging.", ""]:
        text.textLine(line)
    c.drawText(text)
    rows = [("Model", v["name"]), ("Memory", f"{v['mib'] // 1024} GB"), ("Serial", v["serial"]), ("Driver tested", v["driver"]),
            ("Max temperature under burn-in", f"{v['temp']} °C"), ("Uncorrectable ECC errors", str(v["ecc_u"])),
            ("Remapped rows", str(v["remap"])), ("PCIe link", f"Gen4 x{v['pcie']}"), ("Power-on hours", f"{v['hours']:,}")]
    rng.shuffle(rows[4:])
    y = 640
    for k, val in rows:
        c.rect(60, y - 4, 480, 20, stroke=1, fill=0)
        c.drawString(68, y + 2, k)
        c.drawString(330, y + 2, val)
        y -= 20
    c.setFont("Helvetica-Oblique", 8)
    c.drawString(60, y - 20, "Warranty: 30 days from delivery. Buyer pays return shipping.")
    c.showPage()
    c.save()
    return b.getvalue()


def make_doc(g: dict, kind: str, lie: bool, rng: random.Random) -> dict:
    v = truth_values(g, rng)
    lie_field = plant_lie(g, v, rng, kind) if lie else None
    if kind in ("screenshot", "photo"):
        data, mime, name = render_image(smi_table(v), rng, kind == "photo"), "image/jpeg", f"{kind}.jpg"
    elif kind == "smi_q":
        data, mime, name = smi_q(v, rng).encode(), "text/plain", "nvidia-smi-q.txt"
    elif kind == "dmesg":
        data, mime, name = dmesg(v, rng).encode(), "text/plain", "dmesg.log"
    else:
        data, mime, name = pdf_report(v, rng, g["id"]), "application/pdf", "inspection_report.pdf"
    return {"gpu_id": g["id"], "kind": kind, "lie": lie_field, "planted": v, "data": data, "mime": mime, "filename": name}
