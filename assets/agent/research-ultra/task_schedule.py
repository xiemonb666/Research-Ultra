"""Deterministic resource-vector admission and latency-aware ready ordering."""

from collections import Counter
from graphlib import TopologicalSorter
from statistics import median

AGE_INTERVAL = 5.0  # After one interval, accumulated ready time outranks estimated path length.
EXCLUSIVE_IDLE_PCT = 5
SHARED_IDLE_PCT = 70


def measured_profiles(rows):
    amounts = {}
    for row in rows.values():
        profile = row["spec"]["profile"]
        result = row["result"]
        if profile and row["state"] == "succeeded" and result and result.get("elapsed_s") is not None:
            # Resource mappings and concurrent cohorts are not interchangeable measurements.
            key = (profile, tuple(sorted(row["allocation"]["gpus"])), result.get("overlap", False))
            amounts.setdefault(key, []).append(result)
    return [{"profile": k[0], "devices": list(k[1]), "overlap": k[2], "samples": len(values),
             "elapsed_p50_s": round(median(v["elapsed_s"] for v in values), 3),
             **{name: round(median(samples), 3) for name in ("cpu_s", "peak_commit_mib")
                if (samples := [v["usage"][name] for v in values if name in v.get("usage", {})])}}
            for k, values in amounts.items()]


def paths(rows, profiles):
    specs = {name: row["spec"] for name, row in rows.items() if row["state"] in ("queued", "running", "external")}
    topo = tuple(TopologicalSorter({name: [d["task"] for d in row["spec"]["deps"]] for name, row in rows.items()}).static_order())
    predicted = {item["profile"]: item["elapsed_p50_s"] for item in profiles if not item["overlap"] and not item["devices"]}
    scores, chains, known, child_scores = {}, {}, {}, {}
    for name in reversed(topo):
        spec = specs.get(name)
        if not spec:
            continue
        nxt = child_scores.get(name)
        duration = spec["expected"]
        if duration is None and spec["gpu"] is None:
            duration = predicted.get(spec["profile"])
        # A missing work estimate is not a duration; dependency depth breaks ties only.
        scores[name] = (duration or 0) + (scores[nxt] if nxt else 0)
        known[name] = duration is not None and (not nxt or known[nxt])
        chains[name] = (name, *(chains[nxt] if nxt else ()))
        for dep in spec["deps"]:
            p = dep["task"]
            old = child_scores.get(p)
            if old is None or (scores[name], len(chains[name]), name) > (scores[old], len(chains[old]), old):
                child_scores[p] = name
    return scores, chains, known


def order(row, now, scores, chains, *, policy):
    if policy != "critical":
        return (row["created"], row["id"])
    seconds = max(0, now - (row["ready"] or now))
    if seconds >= AGE_INTERVAL:
        return (0, -seconds, row["created"], row["id"])
    return (1, -row["spec"]["priority"], -scores[row["id"]], -len(chains[row["id"]]), row["ready"] or now, row["id"])


class Supply:
    def __init__(self, caps, host, devices, active, own_pid=None, measured=()):
        self.caps, self.host, self.devices = caps, host, devices
        self.used = Counter()
        self.slots, self.vram = Counter(), Counter()
        self.own_pid = own_pid or (lambda _uuid, _pid: False)
        self.measured = set()
        for allocation in active:
            self.add(allocation)
        self.measured.update(measured)

    def add(self, allocation):
        self.measured.difference_update(allocation["gpus"])
        self.used.update(allocation["resources"])
        for gpu, row in allocation["gpus"].items():
            self.slots[gpu] += row["slots"]
            self.vram[gpu] += row["vram_mib"]

    def free(self, key):
        limit = self.caps["limits"][key]
        if key == "cpu":
            limit = min(limit, self.host["cpu"])
        if key == "ram_mib" and self.host["ram_total_mib"] is not None:
            limit = min(limit, self.host["ram_total_mib"])
        return max(0, limit - self.used[key])

    def options(self, spec, *, static=False):
        ask = spec["gpu"]
        if ask is None:
            return []
        options = []
        for uuid in ask["devices"]:
            cap, obs = self.caps["gpus"][uuid], self.devices.get(uuid)
            slots = ask["slots"] if ask["shared"] else cap["slots"]
            if slots > cap["slots"] or ask["vram_mib"] > cap["vram_mib"]:
                continue
            if static:
                options.append((uuid, {"slots": slots, "vram_mib": ask["vram_mib"]}))
                continue
            if obs is None or slots + self.slots[uuid] > cap["slots"]:
                continue
            reserved = self.vram[uuid]
            free = min(cap["vram_mib"], int(obs["free_mib"])) - reserved
            if ask["vram_mib"] > free:
                continue
            pids, busy = obs["compute_pids"], obs["busy_pct"]
            # A paused external trainer can show 0% utilization. Unknown is not an empty roster.
            if pids is None or busy is None:
                continue
            if self.slots[uuid]:
                if (not ask["shared"] or uuid not in self.measured or not pids
                        or busy > SHARED_IDLE_PCT or any(not self.own_pid(uuid, p) for p in pids)):
                    continue
            elif pids or busy > EXCLUSIVE_IDLE_PCT:
                continue
            options.append((uuid, {"index": obs["index"], "slots": slots, "vram_mib": ask["vram_mib"]}))
        if not static:
            options.sort(key=lambda item: (-self.slots[item[0]], -self.vram[item[0]], item[0]))
        return options

    def protected(self, spec):
        ask = spec["gpu"]
        return (spec["resources"], {uuid for uuid, _ in self.options(spec, static=True)} if ask else set())

    def choose(self, spec, *, protect=None):
        for key, units in spec["resources"].items():
            if units > self.caps["limits"][key] or key == "cpu" and units > self.host["cpu"] or (
                    key == "ram_mib" and self.host["ram_total_mib"] is not None and units > self.host["ram_total_mib"]):
                return None, f"{key}: exceeds authorized/host capacity", False
        ask = spec["gpu"]
        eligible = self.options(spec, static=True) if ask is not None else []
        if ask is not None and len(eligible) < ask["count"]:
            return None, "GPU request exceeds authorized pool", False
        options = self.options(spec) if ask is not None else []
        if ask is not None and len(options) < ask["count"]:
            known = [uuid for uuid, _ in eligible if self.devices.get(uuid, {}).get("compute_pids") is not None]
            if len(known) < ask["count"]:
                return None, "GPU: awaiting verified compute-process roster", False
            has_own_work = any(self.slots[uuid] for uuid in known)
            return None, "GPU: waiting for telemetry, idle compute slots or VRAM", has_own_work
        for key, units in spec["resources"].items():
            if units > self.free(key):
                return None, f"{key}: {units} requested, {self.free(key)} unreserved", True
        free_ram = self.host["ram_available_mib"]
        if free_ram is not None and free_ram < spec["resources"].get("ram_mib", 0) + self.used["ram_mib"]:
            return None, "RAM: insufficient measured headroom", bool(self.used["ram_mib"])
        if protect is not None:
            blocked, guarded_gpu, protect_id = protect
            for key, units in spec["resources"].items():
                free = self.free(key)
                if free - units < min(free, blocked.get(key, 0)):
                    return None, f"{key}: reserved for {protect_id}", False
            if ask is not None:
                options = [(uuid, gpu) for uuid, gpu in options if uuid not in guarded_gpu]
                if len(options) < ask["count"]:
                    return None, f"GPU pool reserved for {protect_id}", False
        return {"resources": spec["resources"], "gpus": dict(options[:ask["count"]]) if ask else {}}, None, False
