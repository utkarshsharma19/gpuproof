"""SLA as a document: templates grounded in real published GPU cloud SLAs, a clause library, recommendations, PDF.

Benchmarks were read from the providers' public pages on 2026-11-28. They are used for comparison and as
starting points only; GPUProof's terms are its own. Not legal advice.
"""
from __future__ import annotations

import io
import re
import time

BENCHMARKS = [
    {"id": "do_gpu", "provider": "DigitalOcean", "doc": "GPU Droplet SLA", "date": "2025-10-21",
     "url": "https://www.digitalocean.com/sla/gpu-droplets",
     "uptime": 99.0, "tiers": [[99.0, 10], [95.0, 25], [90.0, 50]], "unit": "5-minute intervals, per GPU node, monthly",
     "claim": "notice within 24 hours; request within 3 months", "max_credit": 50,
     "note": "Downtime = node has no external connectivity. Scheduled maintenance excluded."},
    {"id": "voltage_vm", "provider": "Voltage Park", "doc": "Virtual Machine / Node SLA", "date": "2025-01-05",
     "url": "https://www.voltagepark.com/virtual-machine-sla",
     "uptime": 99.5, "tiers": [[99.5, 10], [95.0, 25], [90.0, 100]], "unit": "whole minutes, per GPU VM or node, monthly",
     "claim": "within 30 days, with logs or monitoring data", "max_credit": 100,
     "note": "Downtime includes hardware failure; clock stops when a replacement machine is ready."},
    {"id": "aws_ec2", "provider": "AWS", "doc": "Amazon Compute SLA (instance level)", "date": "2022-05-25",
     "url": "https://aws.amazon.com/compute/sla/",
     "uptime": 99.5, "tiers": [[99.5, 10], [99.0, 30], [95.0, 100]], "unit": "minutes, per instance, monthly",
     "claim": "by the end of the second billing cycle, with logs", "max_credit": 100,
     "note": "Unavailable = no external connectivity. Region-level target is 99.99%."},
    {"id": "nvidia_cloud", "provider": "NVIDIA", "doc": "Cloud Services SLA (DGX Cloud and others)", "date": "2025-11-05",
     "url": "https://www.nvidia.com/en-us/agreements/service-level-agreement/nvidia-cloud-services-service-level-agreement",
     "uptime": 99.0, "tiers": [[99.0, 10], [95.0, 25]], "unit": "15-minute checks, platform level, monthly",
     "claim": "within 2 months of the incident", "max_credit": 25, "note": "Critical issues: 24-hour resolution target (not a guarantee)."},
    {"id": "vast", "provider": "Vast.ai", "doc": "Terms of Service", "date": "2026-09-01", "url": "https://vast.ai/terms",
     "uptime": None, "tiers": [], "unit": None, "claim": None, "max_credit": 0,
     "note": "No uptime SLA: hosts are independent; credits spent are final."},
    {"id": "together", "provider": "Together AI", "doc": "Terms of Service", "date": "2026-05-19", "url": "https://www.together.ai/terms-of-service",
     "uptime": None, "tiers": [], "unit": None, "claim": None, "max_credit": 0,
     "note": "No uptime guarantee unless agreed in an order form."},
]

# GPUProof's own templates. They lean on what the platform actually does: signed telemetry measures downtime,
# the monitor raises alerts, the agent sets up and wipes renter access, the firewall follows agreed rules, and the
# trust level limits what an owner can credibly promise. Published SLAs are shown only for comparison.
TEMPLATES = {
    "starter": {"label": "Starter", "who": "Dev work, tests and short jobs", "min_level": 1,
                "set": {"uptime_pct": 99.0, "credit_tiers": [[99.0, 10], [95.0, 25], [90.0, 50]], "max_credit_pct": 50,
                        "downtime_unit_min": 5, "claim_days": 14, "replacement_hours": 48, "response_hours": 24,
                        "maintenance_notice_hours": 24, "maintenance_max_hours_month": 8, "max_temp_c": 90,
                        "clauses": [{"key": "data_wipe", "params": {"hours": 1}}, {"key": "network_scope"}]}},
    "production": {"label": "Production", "who": "Inference services and multi-day training", "min_level": 2,
                   "set": {"uptime_pct": 99.5, "credit_tiers": [[99.5, 10], [99.0, 25], [95.0, 50], [90.0, 100]], "max_credit_pct": 100,
                           "downtime_unit_min": 1, "claim_days": 30, "replacement_hours": 24, "response_hours": 8,
                           "maintenance_notice_hours": 48, "maintenance_max_hours_month": 4, "max_temp_c": 88,
                           "clauses": [{"key": "data_wipe", "params": {"hours": 1}}, {"key": "network_scope"},
                                       {"key": "support_severity"}, {"key": "termination", "params": {"count": 3}}]}},
    "critical": {"label": "Critical", "who": "Business-critical or sensitive work", "min_level": 3,
                 "set": {"uptime_pct": 99.5, "credit_tiers": [[99.5, 25], [99.0, 50], [95.0, 100]], "max_credit_pct": 100,
                         "downtime_unit_min": 1, "claim_days": 60, "replacement_hours": 4, "response_hours": 2,
                         "maintenance_notice_hours": 72, "maintenance_max_hours_month": 2, "max_temp_c": 85,
                         "clauses": [{"key": "data_wipe", "params": {"hours": 1}}, {"key": "network_scope"},
                                     {"key": "support_severity", "params": {"critical_h": 1, "major_h": 4, "minor_h": 24}},
                                     {"key": "hardware_replacement", "params": {"hours": 4}}, {"key": "termination", "params": {"count": 2}}]}},
}

# Optional clauses ("+ Add clause"). {name} fields are filled from params; each param has a default.
CLAUSES = {
    "data_wipe": {"title": "Renter data at the end", "why": "The agent already deletes the renter's account at the end; this puts it in writing.",
                  "text": "When the rental ends, the GPUProof agent removes the renter's account, processes and files from the machine "
                          "within {hours} hour(s). The owner will not copy or keep renter data.",
                  "params": {"hours": 1}},
    "support_severity": {"title": "Support response by severity", "why": "Alerts reach the owner instantly; this says how fast they must act on them.",
                         "text": "The owner responds to a critical issue (GPU unusable) within {critical_h} hour(s), "
                                 "a major issue (degraded) within {major_h} hour(s), and other requests within {minor_h} hour(s).",
                         "params": {"critical_h": 2, "major_h": 8, "minor_h": 48}},
    "hardware_replacement": {"title": "Hardware replacement", "why": "Says how fast a failed GPU comes back; the downtime clock runs until it does.",
                             "text": "If the GPU fails, the owner provides an equal or better GPU within {hours} hour(s), "
                                     "or the renter may end the rental and get back all unused fees.",
                             "params": {"hours": 24}},
    "network_scope": {"title": "Network and firewall", "why": "GPUProof applies these rules on the machine, so the contract can point to them.",
                      "text": "The firewall on the machine follows the owner's security rules and the renter's agreed rules in GPUProof. "
                              "The owner will not inspect the content of the renter's traffic. Changes take effect only through GPUProof.",
                      "params": {}},
    "confidential": {"title": "Hardware protection required", "why": "For sensitive work: data stays encrypted even from the owner.",
                     "text": "The rental runs only while the machine is hardware-attested at GPUProof level 4 (confidential VM with "
                             "a verified GPU). If attestation lapses for more than {hours} hour(s), the renter may end the rental with a full refund of unused fees.",
                     "params": {"hours": 1}},
    "fabric": {"title": "Cluster network speed", "why": "Multi-node training is only as fast as the slowest link.",
               "text": "For multi-node rentals, measured all-reduce bandwidth stays at or above {pct}% of the expected value. "
                       "A shortfall counts as one breach per day it lasts.",
               "params": {"pct": 85}},
    "termination": {"title": "Ending the rental for repeated breaches", "why": "Gives the renter a clear way out if the GPU keeps failing.",
                    "text": "If this SLA is breached {count} or more times in 30 days, the renter may end the rental at once and get back all unused fees.",
                    "params": {"count": 3}},
    "acceptable_use": {"title": "Acceptable use", "why": "Protects the owner from illegal use of their machine.",
                       "text": "The renter will not use the GPU for illegal activity, attacks on other systems, or mining cryptocurrency unless the owner allows it in writing.",
                       "params": {}},
    "custom": {"title": "Custom clause", "why": "Anything else both sides agree on.", "text": "{text}", "params": {"text": "Write the clause here."}},
}

REQUIRED_SECTIONS = ["service", "availability", "health", "monitoring", "maintenance", "claims", "exclusions", "liability", "law"]


def render_clause(c: dict) -> str:
    base = CLAUSES.get(c.get("key"), CLAUSES["custom"])
    params = {**base["params"], **(c.get("params") or {})}
    try:
        return base["text"].format(**{k: (str(v)[:600]) for k, v in params.items()})
    except (KeyError, IndexError):
        return str(params.get("text", ""))[:600]


def n(x) -> str:
    """10.0 -> '10', 99.5 -> '99.5'."""
    return f"{x:g}" if isinstance(x, (int, float)) else str(x)


def tiers_text(t: dict) -> str:
    tiers = sorted(t.get("credit_tiers") or [], key=lambda x: -x[0])
    parts = []
    for i, (below, credit) in enumerate(tiers):
        lower = tiers[i + 1][0] if i + 1 < len(tiers) else None
        parts.append(f"below {n(below)}%" + (f" (down to {n(lower)}%)" if lower else "") + f": {n(credit)}% credit")
    return "; ".join(parts) or "no uptime credits"


# Section templates. {field} = an editable term, {ctx.x} = filled from the rental (read-only),
# {credit_tiers} = the credit table. The web viewer renders each {field} as an inline blank; the PDF fills them in.
BASE_SECTIONS = [
    ("service", "Parties and service",
     "This agreement is between {ctx.owner} (owner) and {ctx.renter} (renter) for the rental of {ctx.gpus} on GPUProof "
     "(rental {ctx.rental}), for {ctx.hours} hour(s) at {ctx.rate} per hour."),
    ("availability", "Availability and service credits",
     "The owner keeps each rented GPU available at least {uptime_pct}% of the rental period. A GPU is unavailable when its GPUProof "
     "agent stops sending signed data, the access agent is offline so the renter cannot log in, or GPUProof records a failure (an Xid "
     "error that stops the GPU, or uncorrected memory errors). Downtime is taken from GPUProof's alert records in {downtime_unit_min}-minute "
     "steps, with no claim needed to start the clock. Credits on the fees for the affected period: {credit_tiers}. Each health breach adds "
     "{credit_pct_per_breach}%. Total credit is capped at {max_credit_pct}%."),
    ("health", "Hardware health limits",
     "Temperature stays at or below {max_temp_c} C. Heat throttling lasts at most {max_thermal_throttle_min_per_day} minutes per day. "
     "At most {max_uncorrectable_ecc_per_week} uncorrected memory errors and {bus_drops_allowed} bus drops per week. The PCIe link runs at "
     "x{min_pcie_width} or wider. Warranty: {warranty_months} months from first use."),
    ("monitoring", "Monitoring and evidence",
     "The GPUProof agent on the machine sends signed, chained telemetry. GPUProof checks it automatically and keeps the records. These "
     "records are the agreed evidence for availability and health, and neither side may alter them. {data_use}"),
    ("maintenance", "Maintenance",
     "Planned maintenance needs {maintenance_notice_hours} hours' notice through GPUProof and may not exceed {maintenance_max_hours_month} "
     "hours per month. Notified maintenance within that limit is not downtime; anything beyond it is."),
    ("claims", "Response, replacement and claims",
     "The owner responds to problems within {response_hours} hour(s) and restores or replaces a failed GPU within {replacement_hours} "
     "hour(s). GPUProof calculates credits; the renter may raise a claim within {claim_days} days of the period."),
]
END_SECTIONS = [
    ("exclusions", "What does not count",
     "Downtime caused by the renter's own software or actions, notified maintenance within the limit, events outside the owner's "
     "reasonable control (such as wide power or internet outages), or suspension for breaking GPUProof's terms."),
    ("liability", "Liability", "{liability_cap}"),
    ("law", "Law and disputes", "Governing law: {governing_law}. {dispute_resolution}"),
]
FIELD_RE = re.compile(r"\{([a-z0-9_.]+)\}")


def section_templates(t: dict) -> list[dict]:
    """Ordered sections with templates. Clause params appear as {c<i>.<param>}."""
    out = [{"id": i, "title": ti, "template": tp} for i, ti, tp in BASE_SECTIONS]
    for i, c in enumerate(t.get("clauses") or []):
        base = CLAUSES.get(c.get("key"), CLAUSES["custom"])
        tp = FIELD_RE.sub(lambda m: "{c%d.%s}" % (i, m.group(1)), base["text"])
        out.append({"id": f"clause-{i}", "title": c.get("title") or base["title"], "template": tp, "added": True, "index": i, "key": c.get("key")})
    out += [{"id": i, "title": ti, "template": tp} for i, ti, tp in END_SECTIONS]
    for k, sec in enumerate(out):
        sec["number"] = k + 1
    return out


def fill(template: str, t: dict, ctx: dict) -> str:
    def val(m):
        name = m.group(1)
        if name.startswith("ctx."):
            return str(ctx.get(name[4:], ""))
        if name == "credit_tiers":
            return tiers_text(t)
        if name.startswith("c") and "." in name and name[1:name.index(".")].isdigit():
            i, p = int(name[1:name.index(".")]), name[name.index(".") + 1:]
            cl = (t.get("clauses") or [])[i]
            base = CLAUSES.get(cl.get("key"), CLAUSES["custom"])
            return str({**base["params"], **(cl.get("params") or {})}.get(p, ""))[:600]
        return n(t.get(name, ""))
    return FIELD_RE.sub(val, template)


def sections(t: dict, ctx: dict) -> list[dict]:
    """The agreement as numbered sections with filled-in text (PDF) and templates (web viewer)."""
    return [sec | {"text": fill(sec["template"], t, ctx), "title_n": f"{sec['number']}. {sec['title']}"} for sec in section_templates(t)]


def recommendations(t: dict, g: dict, ctx: dict) -> list[dict]:
    """Suggestions from THIS GPU's own measured data (signed telemetry, alerts, trust level). Each has a one-click fix."""
    out = []
    days = g.get("days") or []
    lvl = ctx.get("level") or 0

    def rec(rid, level, text, label, patch=None, add_clause=None, data=None):
        out.append({"id": rid, "level": level, "text": text, "label": label, "patch": patch, "add_clause": add_clause, "data": data})

    if days:
        hot = max(days, key=lambda d: d["temp_max"])
        peak = hot["temp_max"]
        if peak >= t["max_temp_c"]:
            v = min(105, int(peak) + 3)
            rec("temp", "warn", f"This GPU reached {peak} C (day {hot['d']}). A {t['max_temp_c']} C limit would be breached on day one.",
                f"Set limit to {v} C", {"max_temp_c": v}, data=f"peak {peak} C")
        elif t["max_temp_c"] - peak > 12:
            v = int(peak) + 6
            rec("temp", "info", f"Its hottest reading is {peak} C, so {t['max_temp_c']} C gives the renter little protection.",
                f"Tighten to {v} C", {"max_temp_c": v}, data=f"peak {peak} C")
        thr = max(d.get("thr_thermal_min", 0) for d in days)
        if thr > t["max_thermal_throttle_min_per_day"]:
            rec("throttle", "warn", f"It already slowed itself down from heat for {thr} min in one day; the limit is {t['max_thermal_throttle_min_per_day']} min. "
                "Fix cooling, or set a limit you can keep.", f"Allow {thr + 10} min/day", {"max_thermal_throttle_min_per_day": thr + 10}, data=f"{thr} min/day")
        unc = sum(d.get("ecc_uncorr", 0) for d in days)
        corr = sum(d.get("ecc_corr", 0) for d in days)
        if unc > t["max_uncorrectable_ecc_per_week"]:
            rec("ecc_unc", "warn", f"It logged {unc} uncorrected memory error(s) in its data. Promising {t['max_uncorrectable_ecc_per_week']} is a likely breach; "
                "consider servicing the card before renting it.", "Keep limit, service first", data=f"{unc} uncorrected")
        elif corr > 50:
            rec("ecc_corr", "info", f"It logged {corr} corrected memory errors. They are fixed by the GPU, but a rising count often comes before failure. "
                "A faster replacement promise reassures renters.", "Add replacement clause", add_clause="hardware_replacement", data=f"{corr} corrected")
        narrow = min(d.get("pcie_width", 16) for d in days)
        if narrow < t["min_pcie_width"]:
            rec("pcie", "warn", f"Its PCIe link ran at x{narrow}, below the x{t['min_pcie_width']} in the terms.", f"Set to x{narrow}", {"min_pcie_width": narrow}, data=f"x{narrow}")
    outages = ctx.get("outage_alerts", 0)
    if outages and t["uptime_pct"] >= 99.5:
        rec("uptime_history", "warn", f"GPUProof recorded {outages} time(s) this machine stopped sending data. {t['uptime_pct']}% allows only "
            f"{round(ctx.get('hours', 24) * 60 * (1 - t['uptime_pct'] / 100))} min of downtime in this rental.", "Use 99.0%", {"uptime_pct": 99.0}, data=f"{outages} outage alert(s)")
    tmpl = TEMPLATES.get(t.get("template") or "")
    if tmpl and not ctx.get("synthetic") and lvl < tmpl["min_level"] and t.get("template") != "starter":
        rec("level", "warn", f"The {tmpl['label']} template expects trust level L{tmpl['min_level']} or higher; this GPU is at L{lvl}. "
            "Its data cannot fully back these promises yet.", "Switch to Starter", {"template": "starter", **TEMPLATES["starter"]["set"]}, data=f"L{lvl}")
    if tmpl and not ctx.get("synthetic") and lvl < 1 and t.get("template") == "starter":
        rec("level0", "warn", "This GPU has no signed data from the GPUProof agent yet, so nothing in this agreement can be measured.",
            "Owner: install the agent", data="L0")
    if not ctx.get("access_agent"):
        rec("access", "warn", "The access agent is not running on this machine, so the renter cannot get SSH access and every hour would count as downtime.",
            "Owner: run the serve command", data="access agent offline")
    keys = {c.get("key") for c in t.get("clauses") or []}
    if ctx.get("multi_node") and "fabric" not in keys:
        rec("fabric", "warn", "This rental spans several machines; training speed depends on the network between them.", "Add clause", add_clause="fabric")
    if ctx.get("protection") == "protected" and "confidential" not in keys:
        rec("confidential", "info", "This machine is hardware-attested (L4), so the owner can promise the renter's data stays encrypted.", "Add clause", add_clause="confidential", data="L4")
    if ctx.get("hours", 0) >= 72 and "hardware_replacement" not in keys and not any(r["id"] == "ecc_corr" for r in out):
        rec("replacement", "info", "Rentals of 3 days or more should say how fast a failed GPU is replaced.", "Add clause", add_clause="hardware_replacement")
    if "data_wipe" not in keys:
        rec("data_wipe", "info", "The agent already deletes the renter's account at the end; put that in writing.", "Add clause", add_clause="data_wipe")
    return out


def compare(t: dict) -> list[dict]:
    """How these terms compare with the published SLAs."""
    rows = []
    for b in BENCHMARKS:
        rows.append({"provider": b["provider"], "doc": b["doc"], "date": b["date"], "url": b["url"], "uptime": b["uptime"],
                     "tiers": b["tiers"], "max_credit": b["max_credit"], "note": b["note"],
                     "vs": None if b["uptime"] is None else ("stricter" if t["uptime_pct"] > b["uptime"] else "same" if t["uptime_pct"] == b["uptime"] else "looser")})
    return rows


def pdf(t: dict, ctx: dict, signatures: list[tuple[str, str, float | None]], terms_hash: str) -> bytes:
    from reportlab.lib.pagesizes import LETTER
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from reportlab.lib import colors
    from xml.sax.saxutils import escape

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=LETTER, leftMargin=0.9 * inch, rightMargin=0.9 * inch, topMargin=0.8 * inch, bottomMargin=0.8 * inch,
                            title=f"GPUProof SLA {ctx['sla_id']}", author="GPUProof")
    ss = getSampleStyleSheet()
    h = ParagraphStyle("h", parent=ss["Heading2"], fontSize=12, spaceBefore=10, spaceAfter=4)
    body = ParagraphStyle("b", parent=ss["BodyText"], fontSize=10, leading=14)
    small = ParagraphStyle("s", parent=body, fontSize=8, leading=11, textColor=colors.HexColor("#555555"))
    story = [Paragraph("Service Level Agreement", ss["Title"]),
             Paragraph(escape(f"GPUProof · {ctx['sla_id']} · rental {ctx['rental']} · template: {TEMPLATES.get(t.get('template'), {}).get('label', 'Custom')}"), small),
             Spacer(1, 8)]
    for sec in sections(t, ctx):
        story += [Paragraph(escape(sec["title_n"]), h), Paragraph(escape(sec["text"]), body)]
    story += [Spacer(1, 14), Paragraph("Signatures", h)]
    rows = [["Party", "Name", "Signed"]] + [[r, n, time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(at)) if at else "not signed"] for r, n, at in signatures]
    tbl = Table(rows, colWidths=[1.2 * inch, 2.6 * inch, 2.6 * inch])
    tbl.setStyle(TableStyle([("FONT", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 9),
                             ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.grey), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    story += [tbl, Spacer(1, 10),
              Paragraph(escape(f"Terms fingerprint (SHA-256): {terms_hash}. Signatures in GPUProof bind to exactly these terms."), small),
              Paragraph(escape("Availability and health are measured from GPUProof's signed telemetry and alert records. "
                               "Prototype document generated by GPUProof; not legal advice."), small)]
    doc.build(story)
    return buf.getvalue()


def safe_filename(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", s)[:80]
