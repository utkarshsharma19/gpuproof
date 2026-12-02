"""Network rules for a rental. Preview only: nothing is applied to any machine.

Ember turns plain English into structured rules and explains conflicts.
Code does everything else: overlap checks, who wins, and the effective policy.

Fixed policy: default deny all inbound, allow all outbound. Owner rules are the
floor. A renter allow that overlaps an owner deny loses, and code proposes a
narrower rule the owner would accept.
"""
from __future__ import annotations

import ipaddress
import json
import re
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from .llm import parse_json

MAX_PORT = 65535


class Peer(BaseModel):
    type: Literal["any", "cidr", "host"]
    value: str = "any"

    @model_validator(mode="after")
    def _norm(self):
        v = (self.value or "").strip().lower()
        if self.type == "any" or v in ("", "any", "anywhere", "0.0.0.0/0", "*"):
            self.type, self.value = "any", "any"
            return self
        try:
            net = ipaddress.ip_network(v, strict=False)
            self.type, self.value = "cidr", str(net)
            return self
        except ValueError:
            pass
        if self.type == "cidr":
            if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", v):
                raise ValueError(f"bad cidr {v!r}")
            self.type = "host"
        self.value = v
        return self


def parse_ports(spec: str) -> list[tuple[int, int]]:
    """'any' | '22' | '8000-8010' | '22,443' -> sorted merged ranges."""
    s = str(spec).strip().lower().replace(" ", "")
    if s in ("", "any", "all", "*"):
        return [(0, MAX_PORT)]
    out = []
    for part in s.split(","):
        if "-" in part:
            a, b = part.split("-", 1)
            lo, hi = int(a), int(b)
        else:
            lo = hi = int(part)
        if not (0 <= lo <= hi <= MAX_PORT):
            raise ValueError(f"bad port range {part!r}")
        out.append((lo, hi))
    out.sort()
    merged = [out[0]]
    for lo, hi in out[1:]:
        if lo <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(hi, merged[-1][1]))
        else:
            merged.append((lo, hi))
    return merged


def format_ports(ranges: list[tuple[int, int]]) -> str:
    if ranges == [(0, MAX_PORT)]:
        return "any"
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in ranges)


class Rule(BaseModel):
    id: str = ""
    party: Literal["owner", "renter"] = "owner"
    action: Literal["allow", "deny"]
    direction: Literal["inbound", "outbound"]
    protocol: Literal["tcp", "udp", "icmp", "any"] = "any"
    ports: str = "any"
    peer: Peer = Field(default_factory=lambda: Peer(type="any"))
    source_text: str = ""
    note: str = ""

    @field_validator("action", "direction", "protocol", mode="before")
    @classmethod
    def _lower(cls, v):
        v = str(v).strip().lower()
        return {"block": "deny", "drop": "deny", "reject": "deny", "permit": "allow",
                "ingress": "inbound", "egress": "outbound", "all": "any"}.get(v, v)

    @model_validator(mode="after")
    def _ports(self):
        if self.protocol == "icmp":
            self.ports = "any"
        self.ports = format_ports(parse_ports(self.ports))
        return self

    def port_ranges(self):
        return parse_ports(self.ports)


# ---------- overlap (pure code, unit tested) ----------

def _ports_intersect(a, b):
    out = []
    for lo1, hi1 in a:
        for lo2, hi2 in b:
            lo, hi = max(lo1, lo2), min(hi1, hi2)
            if lo <= hi:
                out.append((lo, hi))
    return out


def _ports_subtract(a, b):
    out = list(a)
    for lo2, hi2 in b:
        nxt = []
        for lo1, hi1 in out:
            if hi2 < lo1 or lo2 > hi1:
                nxt.append((lo1, hi1))
                continue
            if lo1 < lo2:
                nxt.append((lo1, lo2 - 1))
            if hi2 < hi1:
                nxt.append((hi2 + 1, hi1))
        out = nxt
    return out


def peer_overlap(a: Peer, b: Peer):
    """Return the overlapping Peer, None if disjoint, or 'unresolved' (host vs cidr)."""
    if a.type == "any":
        return b
    if b.type == "any":
        return a
    if a.type == "host" and b.type == "host":
        return a if a.value == b.value else None
    if a.type != b.type:
        return "unresolved"
    na, nb = ipaddress.ip_network(a.value), ipaddress.ip_network(b.value)
    if na.version != nb.version or not na.overlaps(nb):
        return None
    return a if na.prefixlen >= nb.prefixlen else b


def overlap(a: Rule, b: Rule):
    """Overlap between two rules, or None. Ignores action."""
    if a.direction != b.direction:
        return None
    if a.protocol != b.protocol and "any" not in (a.protocol, b.protocol):
        return None
    proto = b.protocol if a.protocol == "any" else a.protocol
    ports = _ports_intersect(a.port_ranges(), b.port_ranges())
    if not ports:
        return None
    peer = peer_overlap(a.peer, b.peer)
    if peer is None:
        return None
    return {"direction": a.direction, "protocol": proto, "ports": format_ports(ports),
            "peer": peer if isinstance(peer, str) else peer.model_dump(),
            "unresolved_host": peer == "unresolved"}


def narrow(r: Rule, deny: Rule) -> list[Rule]:
    """Parts of renter allow `r` that do not touch owner deny `deny`."""
    ov = overlap(r, deny)
    if ov is None:
        return [r]
    # 1. Keep the ports the owner did not block.
    rest = _ports_subtract(r.port_ranges(), deny.port_ranges())
    if rest:
        return [r.model_copy(update={"id": r.id + "n", "ports": format_ports(rest),
                                     "note": f"narrowed: ports the owner blocks removed"})]
    # 2. Keep the address space the owner did not block.
    if not ov["unresolved_host"] and deny.peer.type == "cidr" and r.peer.type in ("any", "cidr"):
        big = ipaddress.ip_network("0.0.0.0/0" if r.peer.type == "any" else r.peer.value)
        small = ipaddress.ip_network(deny.peer.value)
        if big.version == small.version and small != big and small.subnet_of(big):
            parts = sorted(big.address_exclude(small))
            if len(parts) <= 4:
                return [r.model_copy(update={"id": f"{r.id}n{i + 1}",
                                             "peer": Peer(type="cidr", value=str(p)),
                                             "note": "narrowed: owner-blocked range removed"})
                        for i, p in enumerate(parts)]
            # Too many pieces to list; the owner deny sits above it in the
            # policy, so the overlapping part stays blocked.
            prev = r.note[len("except "):] + ", " if r.note.startswith("except ") else ""
            return [r.model_copy(update={"id": r.id + "n",
                                         "note": f"except {prev}{deny.peer.value}"})]
    # 3. Protocol: renter asked for any, owner blocked one protocol.
    if r.protocol == "any" and deny.protocol in ("tcp", "udp") and r.ports != "any":
        other = "udp" if deny.protocol == "tcp" else "tcp"
        return [r.model_copy(update={"id": r.id + "n", "protocol": other,
                                     "note": f"narrowed: {deny.protocol} removed"})]
    return []


def describe(r: Rule | dict) -> str:
    r = r if isinstance(r, Rule) else Rule(**r)
    verb = "Allow" if r.action == "allow" else "Block"
    proto = "all traffic" if r.protocol == "any" else r.protocol.upper()
    ports = "" if r.ports == "any" else f" port{'s' if (',' in r.ports or '-' in r.ports) else ''} {r.ports}"
    where = "from" if r.direction == "inbound" else "to"
    peer = "anywhere" if r.peer.type == "any" else r.peer.value
    tail = f" {r.note}" if r.note.startswith("except ") else ""
    return f"{verb} {r.direction} {proto}{ports} {where} {peer}{tail}"


def find_conflicts(owner: list[Rule], renter: list[Rule]) -> list[dict]:
    out = []
    for r in renter:
        if r.action != "allow":
            continue  # renter denies only restrict more; never a conflict
        for o in owner:
            if o.action != "deny":
                continue
            ov = overlap(o, r)
            if ov is None:
                continue
            prop = narrow(r, o)
            out.append({
                "rule_a": o.model_dump(), "rule_b": r.model_dump(), "overlap": ov,
                "kind": "unresolved_host" if ov["unresolved_host"] else "owner_deny_vs_renter_allow",
                "resolution": "owner_wins",
                "proposal": [p.model_dump() for p in prop],
                "proposal_text": ("; ".join(describe(p) for p in prop) if prop
                                  else "Drop this renter rule. The owner blocks all of it."),
                "explanation": None,
            })
    return out


def effective_policy(owner: list[Rule], renter: list[Rule]) -> dict:
    allowed = []
    for r in (x for x in renter if x.action == "allow"):
        pieces = [r]
        for o in (x for x in owner if x.action == "deny"):
            pieces = [p for piece in pieces for p in narrow(piece, o)]
        allowed.extend(("renter" if p is r else "renter (narrowed)", p) for p in pieces)
    default_in = Rule(id="default-in", party="owner", action="deny", direction="inbound",
                      source_text="default: block all inbound")
    default_out = Rule(id="default-out", party="owner", action="allow", direction="outbound",
                       source_text="default: allow all outbound")
    ordered = ([("owner", o) for o in owner if o.action == "deny"]
               + [("renter", r) for r in renter if r.action == "deny"]
               + [("owner", o) for o in owner if o.action == "allow"]
               + allowed
               + [("default", default_in), ("default", default_out)])
    return {"rules": [{"origin": who, **rule.model_dump(), "text": describe(rule)}
                      for who, rule in ordered],
            "conflicts": find_conflicts(owner, renter)}


def render_preview(policy: dict) -> str:
    lines = ["Effective rules, checked top to bottom, first match wins (preview only):"]
    for i, r in enumerate(policy["rules"], 1):
        src = f'  ("{r["source_text"]}")' if r.get("source_text") and r["origin"] != "default" else ""
        lines.append(f"{i}. {r['text']}  [{r['origin']}]{src}")
    return "\n".join(lines)


# ---------- model calls ----------

PARSE_SYSTEM = """Turn a person's plain-English network rules for a rented GPU server into JSON.
Return JSON only: {"rules":[{"action":"allow|deny","direction":"inbound|outbound",
"protocol":"tcp|udp|icmp|any","ports":"any | 22 | 8000-8010 | 22,443",
"peer":{"type":"any|cidr|host","value":"any | 203.0.113.0/24 | office.example.com"},
"source_text":"the words this rule came from","note":"optional short note"}]}
Common ports: ssh 22, http 80, https 443, jupyter 8888, rdp 3389, ping = icmp.
"block", "no", "never" mean deny. "inbound" = traffic coming to the server; "outbound" = leaving it.
A single IP is a cidr with /32. A domain name is a host. If no peer is named, use any.
If ports are named but no protocol is, the protocol is tcp (except dns 53 and wireguard, which are udp).
Use "any" protocol only when no port and no protocol are named.
One rule per instruction. Do not invent rules the text does not ask for."""

EXPLAIN_SYSTEM = """You explain network rule conflicts on a rented GPU server to non-experts.
The owner's rules always win. For each conflict write one or two plain sentences: what the renter
asked for, what the owner blocks, and what happens. Then restate the proposed fix in plain words.
Return JSON only: {"explanations":[{"index":0,"explanation":"...","proposal":"..."}]}"""


class RulesParseError(RuntimeError):
    pass


def parse_rules(client, party: str, text: str) -> list[Rule]:
    text = text.strip()[:1500]
    if not text:
        return []
    user = f"Party: {party}\nText: {text}"
    err = None
    for attempt in range(2):
        prompt = user if attempt == 0 else f"{user}\n\nYour last answer was invalid: {err}. Fix it."
        reply = client.chat("parse_rules", PARSE_SYSTEM, prompt, 2000)
        try:
            raw = parse_json(reply.text)
            items = raw["rules"] if isinstance(raw, dict) else raw
            rules = []
            for i, it in enumerate(items, 1):
                it = {**it, "id": f"{party}-{i}", "party": party}
                rules.append(Rule(**it))
            return rules
        except (ValidationError, ValueError, KeyError, TypeError, json.JSONDecodeError) as e:
            err = str(e)[:300]
    raise RulesParseError(f"could not parse {party} rules: {err}")


def explain_conflicts(client, conflicts: list[dict]) -> list[dict]:
    if not conflicts:
        return conflicts
    items = [{"index": i, "owner_rule": describe(c["rule_a"]), "owner_words": c["rule_a"]["source_text"],
              "renter_rule": describe(c["rule_b"]), "renter_words": c["rule_b"]["source_text"],
              "kind": c["kind"], "proposal_text": c["proposal_text"]}
             for i, c in enumerate(conflicts)]
    fallback = "The renter asked to allow traffic that the owner blocks. The owner's rule wins."
    try:
        reply = client.chat("explain_conflicts", EXPLAIN_SYSTEM,
                            "Conflicts:" + json.dumps(items), 1500 + 300 * len(items))
        got = {int(e["index"]): e for e in parse_json(reply.text).get("explanations", [])}
    except Exception:
        got = {}
    for i, c in enumerate(conflicts):
        e = got.get(i, {})
        c["explanation"] = str(e.get("explanation") or fallback)[:500]
        # The fix itself always comes from code; Ember only rewords it.
        c["proposal_plain"] = str(e.get("proposal") or c["proposal_text"])[:400]
    return conflicts


# ---------- two tiers: owner security rules + renter scope ----------

class Scope(BaseModel):
    """What the owner lets a renter open. Set by the owner only, from a form (no model call)."""
    inbound_ports: str = "22,8000-8999"
    protocols: list[Literal["tcp", "udp", "icmp"]] = ["tcp"]
    require_specific_source: bool = True   # renter may not open a port to the whole internet
    min_prefix: int = Field(default=16, ge=0, le=32)  # smallest network size a renter may allow
    renter_may_change_outbound: bool = False

    @field_validator("inbound_ports")
    @classmethod
    def _p(cls, v):
        return format_ports(parse_ports(v))


def check_renter_rule(rule: Rule, scope: Scope) -> dict:
    """Decide one renter rule against the owner's scope.

    Returns {"result": "accepted"|"narrowed"|"refused", "reasons": [...], "rule": Rule|None}.
    Renter blocks are always accepted: a renter can always make things stricter.
    Owner security denies are applied later by effective_policy, so they always win.
    """
    if rule.action == "deny":
        return {"result": "accepted", "reasons": ["Blocking traffic is always allowed."], "rule": rule}
    if rule.direction == "outbound":
        if scope.renter_may_change_outbound:
            return {"result": "accepted", "reasons": ["Owner lets renters set outbound rules."], "rule": rule}
        return {"result": "refused", "rule": None,
                "reasons": ["The owner does not let renters change outbound rules. "
                            "Outbound traffic is already allowed unless the owner blocks it."]}
    reasons, fixed = [], {}
    # protocol
    if rule.protocol == "any":
        if len(scope.protocols) == 1:
            fixed["protocol"] = scope.protocols[0]
            reasons.append(f"Protocol narrowed to {scope.protocols[0].upper()}, the only one the owner allows.")
        else:
            return {"result": "refused", "rule": None,
                    "reasons": ["Pick one protocol (TCP or UDP). Opening every protocol is not allowed."]}
    elif rule.protocol not in scope.protocols:
        return {"result": "refused", "rule": None,
                "reasons": [f"The owner does not let renters open {rule.protocol.upper()}."]}
    proto = fixed.get("protocol", rule.protocol)
    # ports
    if proto != "icmp":
        inside = _ports_intersect(rule.port_ranges(), parse_ports(scope.inbound_ports))
        if not inside:
            return {"result": "refused", "rule": None,
                    "reasons": [f"Ports {rule.ports} are outside what the owner allows ({scope.inbound_ports})."]}
        if inside != rule.port_ranges():
            fixed["ports"] = format_ports(inside)
            reasons.append(f"Ports narrowed to {fixed['ports']}, inside the owner's allowed ports.")
    # source
    if rule.peer.type == "any" and scope.require_specific_source:
        return {"result": "refused", "rule": None,
                "reasons": ["Opening a port to the whole internet is not allowed. Name your IP or network, "
                            "for example 203.0.113.0/24."]}
    if rule.peer.type == "host":
        return {"result": "refused", "rule": None,
                "reasons": ["Use an IP address or range, not a host name. Host names can change and cannot be checked."]}
    if rule.peer.type == "cidr":
        net = ipaddress.ip_network(rule.peer.value)
        if net.version == 4 and net.prefixlen < scope.min_prefix:
            return {"result": "refused", "rule": None,
                    "reasons": [f"{net} is too wide. The owner allows networks of /{scope.min_prefix} or smaller."]}
    if fixed:
        return {"result": "narrowed", "reasons": reasons,
                "rule": rule.model_copy(update={**fixed, "note": "narrowed to owner scope"})}
    return {"result": "accepted", "reasons": ["Inside the owner's allowed scope."], "rule": rule}
