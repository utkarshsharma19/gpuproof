"""Who owns a machine's IP address? Checked locally, so no owner IP is ever sent to an outside service.

Sources (downloaded by `gpuproof fetch-ipdata`, filtered, saved to gpuproof/seed/hosting_ranges.csv):
  - Official cloud IP range files: AWS, Google Cloud, Oracle Cloud, DigitalOcean.
  - IPtoASN (https://iptoasn.com, public domain, PDDL 1.0): which network (ASN) owns each IP block.
    Only blocks owned by known cloud or data-centre networks are kept.

Two kinds of result:
  cloud       - a cloud provider's network. The machine is the provider's; it can only be a test machine.
  datacenter  - a hosting / colocation network. Could be the owner's own server in a rented rack,
                so it is flagged for an admin to review, not blocked.
"""
from __future__ import annotations

import bisect
import csv
import gzip
import io
import ipaddress
import json
import re
import urllib.request
from functools import lru_cache
from pathlib import Path

SEED = Path(__file__).parent / "seed" / "hosting_ranges.csv.gz"
SOURCES = {
    "aws": "https://ip-ranges.amazonaws.com/ip-ranges.json",
    "gcp": "https://www.gstatic.com/ipranges/cloud.json",
    "oracle": "https://docs.oracle.com/en-us/iaas/tools/public_ip_ranges.json",
    "digitalocean": "https://digitalocean.com/geo/google.csv",
    "iptoasn": "https://iptoasn.com/data/ip2asn-combined.tsv.gz",
}
CREDIT = "IP ownership: cloud providers' published IP ranges, and IPtoASN (iptoasn.com, public domain)."

# (substring of the network's registered name, provider, kind). Matched case-insensitively against AS descriptions.
AS_NAMES = [
    ("amazon", "AWS", "cloud"), ("google", "Google Cloud", "cloud"), ("microsoft", "Microsoft Azure", "cloud"),
    ("oracle", "Oracle Cloud", "cloud"), ("digitalocean", "DigitalOcean", "cloud"), ("linode", "Linode / Akamai", "cloud"),
    ("akamai", "Akamai", "cloud"), ("vultr", "Vultr", "cloud"), ("choopa", "Vultr", "cloud"), ("alibaba", "Alibaba Cloud", "cloud"),
    ("tencent", "Tencent Cloud", "cloud"), ("huawei cloud", "Huawei Cloud", "cloud"), ("ibm cloud", "IBM Cloud", "cloud"),
    ("softlayer", "IBM Cloud", "cloud"), ("coreweave", "CoreWeave", "cloud"), ("lambda", "Lambda", "cloud"),
    ("crusoe", "Crusoe", "cloud"), ("runpod", "RunPod", "cloud"), ("paperspace", "Paperspace", "cloud"),
    ("tensorwave", "TensorWave", "cloud"), ("voltage park", "Voltage Park", "cloud"), ("nebius", "Nebius", "cloud"),
    ("hetzner", "Hetzner", "datacenter"), ("ovh", "OVHcloud", "datacenter"), ("scaleway", "Scaleway", "datacenter"),
    ("online s.a.s", "Scaleway", "datacenter"), ("leaseweb", "Leaseweb", "datacenter"), ("equinix", "Equinix", "datacenter"),
    ("contabo", "Contabo", "datacenter"), ("psychz", "Psychz", "datacenter"),
    ("quadranet", "QuadraNet", "datacenter"), ("hostinger", "Hostinger", "datacenter"), ("ionos", "IONOS", "datacenter"),
    ("colocrossing", "ColoCrossing", "datacenter"), ("datacamp", "DataCamp", "datacenter"), ("m247", "M247", "datacenter"),
    ("servers.com", "Servers.com", "datacenter"), ("phoenixnap", "phoenixNAP", "datacenter"), ("cherry servers", "Cherry Servers", "datacenter"),
]
AS_NAMES += [("cloudflare", "Cloudflare (tunnel or VPN)", "datacenter"), ("ngrok", "ngrok (tunnel)", "datacenter"),
             ("tailscale", "Tailscale (VPN)", "datacenter"), ("nordvpn", "NordVPN", "datacenter"), ("mullvad", "Mullvad VPN", "datacenter"),
             ("proton", "Proton VPN", "datacenter"), ("expressvpn", "ExpressVPN", "datacenter"), ("private internet access", "PIA VPN", "datacenter")]
# Unknown small providers: any network whose registered name says it hosts servers goes to admin review.
GENERIC_HOSTING = re.compile(r"\b(hosting|hoster|webhost|servers?|vps|vds|cloud|datacenter|data ?cent(er|re)|colo|colocation|dedicated|compute|gpu|baremetal|bare metal)\b", re.I)
KIND_RANK = {"cloud": 2, "datacenter": 1}


def _rows_from_official(name: str, raw: bytes):
    if name == "aws":
        d = json.loads(raw)
        for p in d.get("prefixes", []):
            yield p["ip_prefix"], "AWS", "cloud", "AWS published ranges"
        for p in d.get("ipv6_prefixes", []):
            yield p["ipv6_prefix"], "AWS", "cloud", "AWS published ranges"
    elif name == "gcp":
        for p in json.loads(raw).get("prefixes", []):
            pre = p.get("ipv4Prefix") or p.get("ipv6Prefix")
            if pre:
                yield pre, "Google Cloud", "cloud", "Google Cloud published ranges"
    elif name == "oracle":
        for region in json.loads(raw).get("regions", []):
            for c in region.get("cidrs", []):
                yield c["cidr"], "Oracle Cloud", "cloud", "Oracle published ranges"
    elif name == "digitalocean":
        for line in raw.decode().splitlines():
            pre = line.split(",")[0].strip()
            if pre:
                yield pre, "DigitalOcean", "cloud", "DigitalOcean published ranges"


def classify_as(name: str) -> tuple[str, str] | None:
    low = name.lower()
    for key, provider, kind in AS_NAMES:
        if key in low:
            return provider, kind
    if GENERIC_HOSTING.search(name):
        return f"a hosting network ({name.split(' - ')[-1].strip()[:50]})", "datacenter"
    return None


def fetch(dest: Path = SEED, get=None) -> dict:
    """Download the sources, keep only cloud / data-centre blocks, write one sorted CSV."""
    get = get or (lambda url: urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "gpuproof-prototype"}), timeout=120).read())
    rows, counts = [], {}
    for name in ("aws", "gcp", "oracle", "digitalocean"):
        try:
            for pre, prov, kind, src in _rows_from_official(name, get(SOURCES[name])):
                net = ipaddress.ip_network(pre, strict=False)
                rows.append((int(net.network_address), int(net.broadcast_address), net.version, prov, kind, "", src))
                counts[name] = counts.get(name, 0) + 1
        except Exception as e:      # one source down should not stop the rest
            counts[name] = f"failed: {str(e)[:80]}"
    try:
        raw = gzip.decompress(get(SOURCES["iptoasn"])).decode("utf-8", "replace")
        n = 0
        for line in raw.splitlines():
            parts = line.split("\t")
            if len(parts) < 5 or parts[2] == "0":
                continue
            hit = classify_as(parts[4])
            if not hit:
                continue
            a, b = ipaddress.ip_address(parts[0]), ipaddress.ip_address(parts[1])
            rows.append((int(a), int(b), a.version, hit[0], hit[1], f"AS{parts[2]} {parts[4][:60]}", "IPtoASN"))
            n += 1
        counts["iptoasn"] = n
    except Exception as e:
        counts["iptoasn"] = f"failed: {str(e)[:80]}"
    if len(rows) < 1000:
        raise ValueError(f"IP data looks wrong ({len(rows)} rows: {counts}); keeping the old file")
    rows.sort()
    dest.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(dest, "wt", newline="") as f:
        w = csv.writer(f)
        w.writerow(["start", "end", "v", "provider", "kind", "asn", "source"])
        w.writerows(rows)
    load.cache_clear()
    return counts | {"rows": len(rows)}


@lru_cache(maxsize=1)
def load():
    tables = {4: ([], []), 6: ([], [])}
    if not SEED.exists():
        return tables
    for r in csv.DictReader(gzip.open(SEED, "rt")):
        starts, data = tables[int(r["v"])]
        starts.append(int(r["start"]))
        data.append((int(r["end"]), r["provider"], r["kind"], r["asn"], r["source"]))
    return tables


def lookup(ip: str) -> dict | None:
    """The strongest match for this IP, or None. Private and local addresses are never flagged."""
    try:
        a = ipaddress.ip_address(ip.strip())
    except ValueError:
        return None
    if a.is_private or a.is_loopback or a.is_link_local or a.is_reserved or a.is_multicast:
        return None
    starts, data = load()[a.version]
    x = int(a)
    best = None
    # ranges can overlap (official cloud lists inside ASN blocks); look back a little for every range covering x
    i = bisect.bisect_right(starts, x) - 1
    for j in range(i, max(-1, i - 400), -1):
        end, prov, kind, asn, src = data[j]
        if starts[j] <= x <= end:
            cand = {"provider": prov, "kind": kind, "asn": asn, "source": src}
            if not best or KIND_RANK[kind] > KIND_RANK[best["kind"]] or (src != "IPtoASN" and best["source"] == "IPtoASN"):
                best = cand
    return best


def resolve(host: str) -> list[str]:
    import socket
    try:
        return sorted({i[4][0] for i in socket.getaddrinfo(host, None)})[:4]
    except OSError:
        return []
