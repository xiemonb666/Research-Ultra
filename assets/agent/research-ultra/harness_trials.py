"""Executable development contrasts composed from authorized workstation tasks."""

import json
from posixpath import relpath
from pathlib import Path

from task_protocol import (
    artifact_inventory, bindings, bounded_int, fingerprint, gate_reason, ident, input_error, json_text, keys, local_process, receipt_seal, require,
)
from research_evidence import Evidence, label

ARMS = ("reference", "invariant", "domain", "composition")
SCHEMA = """CREATE TABLE IF NOT EXISTS ru_harness_episodes(
    id TEXT PRIMARY KEY, family TEXT NOT NULL, cue TEXT NOT NULL, context TEXT NOT NULL,
    source TEXT REFERENCES ru_harness_episodes(id), parent TEXT REFERENCES ru_harness_episodes(id))"""
ARMS_SCHEMA = """CREATE TABLE IF NOT EXISTS ru_harness_arms(
    episode TEXT NOT NULL REFERENCES ru_harness_episodes(id), lane TEXT NOT NULL,
    task TEXT NOT NULL REFERENCES tasks(id), component TEXT NOT NULL, note TEXT NOT NULL,
    spec TEXT NOT NULL, PRIMARY KEY(episode,lane), UNIQUE(episode,task))"""
ACQUISITIONS_SCHEMA = """CREATE TABLE IF NOT EXISTS ru_harness_acquisitions(
    episode TEXT PRIMARY KEY REFERENCES ru_harness_episodes(id), refs TEXT NOT NULL)"""
FAILED = {"failed", "launch_failed", "invalid_evidence", "timeout", "interrupted", "uncertain"}


def operation(spec, measurements):
    # Normalize destinations separately. Source and configuration bytes are part of the operation.
    output_slots = {path: index for index, path in enumerate(spec["artifacts"])}
    argv = [["artifact", output_slots[arg]] if arg in output_slots else ["argument", arg] for arg in spec["argv"]]
    implementation = {relpath(path, spec["cwd"]): digest for path, digest in spec["inputs"].items() if path not in measurements}
    return fingerprint([spec["exe_sha256"], argv, implementation])


def selected_probes(base, composition, probes, *, changed):
    deps = composition["deps"]
    selected = {lane for lane, probe in probes.items()
                if {"task": probe["task"], "require": "acceptance"} in deps}
    selected_tasks = {probes[lane]["task"] for lane in selected}
    inherited = [dep for dep in deps if dep["require"] != "acceptance" or dep["task"] not in selected_tasks]
    if bool(selected) != changed or inherited != base["deps"]:
        return None
    return sorted(selected)


class Trials:
    def __init__(self, store):
        self.store = store
        self.db = store.db
        self.evidence = Evidence(store)

    def available(self):
        return self.db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='ru_harness_episodes'").fetchone() is not None

    def refs(self, episode):
        if not self.db.execute("SELECT 1 FROM sqlite_schema WHERE name='ru_harness_acquisitions' AND type='table'").fetchone():
            return []
        row = self.db.execute("SELECT refs FROM ru_harness_acquisitions WHERE episode=?", (episode,)).fetchone()
        return json.loads(row[0]) if row else []

    def acquisitions(self, refs, *, verify=False):
        paths, identities = {}, set()
        roots = {tuple(ref) for ref in refs}
        for name, (version, body) in self.evidence.resolve(refs).items():
            if body["category"] == "observation":
                identities.add("acquisition:" + " ".join(body["acquisition"].casefold().split()))
                identities.add("bytes:" + body["sha256"])
            if (name, version) not in roots:
                continue
            require(body["category"] == "observation", "Harness acquisitions must name published observations")
            if verify:
                self.evidence.source(body)
            require(paths.setdefault(body["path"], body["sha256"]) == body["sha256"], "conflicting frozen acquisition bytes")
        return paths, identities

    def pin_acquisitions(self, row, refs, paths):
        require(all(row["spec"]["inputs"].get(path) == digest for path, digest in paths.items()),
                "task inputs must bind every frozen acquisition path and digest")
        if not refs:
            return
        existing = self.evidence.required(row["id"])
        if existing:
            require(all(ref in existing for ref in refs), "task evidence does not bind the declared acquisitions")
        else:
            self.evidence.bind(row["id"], refs)

    def checked_operation(self, spec, measurements):
        changed = input_error(self.store.project, spec)
        require(not changed, changed)
        cwd = self.store.project / spec["cwd"]
        outputs = set(spec["artifacts"])
        for arg in spec["argv"][1:]:
            if not arg or len(arg) > 240 or "\n" in arg or arg.startswith("-") or arg in outputs:
                continue
            try:
                file = (cwd / arg).resolve()
                if file.is_relative_to(self.store.project) and file.is_file():
                    path = file.relative_to(self.store.project).as_posix()
                    require(path in spec["inputs"], "freeze command file arguments in task inputs")
                    if file.suffix.casefold() in {".py", ".pyw", ".ps1", ".sh", ".js", ".mjs", ".ts", ".r", ".jl"}:
                        require(path not in measurements, "script bytes belong to the implementation, not the acquisition")
            except OSError:
                continue
        return operation(spec, measurements)

    def fresh_source(self, source, current_ids, rows, gates):
        if not current_ids:
            return None
        try:
            _, old_ids = self.acquisitions(self.refs(source))
        except ValueError:
            return None
        if not old_ids or not current_ids.isdisjoint(old_ids):
            return None
        arms = self.arm_results(source, rows, gates, verify=True)
        if (self.outcome(arms) != "both_reference_and_composition_accepted" or
                arms["composition"]["operation"] == arms["reference"]["operation"]):
            return None
        from scientific_discovery import Discovery
        excluded = Discovery(self.store).development_exclusions(rows)
        if all(arm["task"] not in excluded for arm in arms.values()):
            return arms["composition"]

    def arm_results(self, episode, rows, gates, *, verify=False, check_evidence=True):
        result = {}
        refs = self.refs(episode)
        try:
            paths, _ = self.acquisitions(refs, verify=verify)
        except (OSError, ValueError):
            paths = None
        arms = self.db.execute("SELECT * FROM ru_harness_arms WHERE episode=?", (episode,))
        for arm in arms:
            name = arm["task"]
            row = rows[name]
            state = row["state"]
            if row["digest"] != arm["spec"] or paths is None:
                state = "invalid_evidence"
            graded = False
            if state == "succeeded":
                try:
                    bound, error = bindings(self.store, row, rows, gates, verify=verify, check_evidence=check_evidence)
                    if error or bound != row["result"]["bindings"]:
                        state = "invalid_evidence"
                    elif verify and (artifact_inventory(self.store.project, row["spec"]) != row["result"]["artifacts"] or
                                     receipt_seal(self.store.project, row["spec"]) != row["result"]["receipt"]):
                        state = "invalid_evidence"
                    else:
                        if verify:
                            self.checked_operation(row["spec"], paths)
                        graded = gate_reason(self.store.project, row, {"task": name, "require": "acceptance"}, gates, verify=verify) is None
                except (OSError, ValueError):
                    state = "invalid_evidence"
            result[arm["lane"]] = {"task": name, "state": state, "independently_accepted": graded,
                                   "component": arm["component"], "operation": operation(row["spec"], paths) if paths is not None else None,
                                   "spec": arm["spec"], "rationale": arm["note"]}
        if all(lane in result for lane in ARMS):
            reference = result["reference"]
            composition = result["composition"]
            probes = {lane: result[lane] for lane in ARMS[1:3]}
            support = selected_probes(rows[reference["task"]]["spec"], rows[composition["task"]]["spec"],
                                      probes, changed=reference["operation"] != composition["operation"])
            composition["supported_by"] = support
            if support is None or any(not probes[lane]["independently_accepted"] for lane in support):
                composition["independently_accepted"] = False
        return result

    @staticmethod
    def outcome(arms):
        if any(arm["state"] in FAILED for arm in arms.values()):
            return "execution_failed_or_invalidated"
        if not all(lane in arms and arms[lane]["state"] == "succeeded" for lane in ARMS):
            return "awaiting_execution"
        if arms["composition"]["supported_by"] is None:
            return "unsupported_composition"
        if not arms["reference"]["independently_accepted"] or not arms["composition"]["independently_accepted"]:
            return "awaiting_independent_acceptance"
        return "both_reference_and_composition_accepted"

    def view(self, rows, gates, limit=16):
        if not self.available():
            return []
        episodes = self.db.execute("SELECT * FROM ru_harness_episodes ORDER BY rowid DESC LIMIT ?", (limit,)).fetchall()
        return [{**dict(episode), "arms": arms, "state": self.outcome(arms)} for episode in episodes
                for arms in [self.arm_results(episode["id"], rows, gates)]]

    def admit(self, raw):
        keys(raw, "id family cue reference component context parent acquisitions", "development episode")
        name, family, cue = (ident(raw.get(key)) for key in ("id", "family", "cue"))
        reference, component = ident(raw.get("reference")), ident(raw.get("component"))
        context = label(raw.get("context"), 300, "applicability conditions")
        self.db.execute(SCHEMA)
        self.db.execute(ARMS_SCHEMA)
        self.db.execute(ACQUISITIONS_SCHEMA)
        require(self.db.execute("SELECT 1 FROM ru_harness_episodes WHERE id=?", (name,)).fetchone() is None, "episode ID is already used")
        rows, gates = self.store.tasks(), self.store.gates()
        row = self.executable(rows, reference)
        parent = ident(raw["parent"]) if "parent" in raw else None
        previous_refs = self.refs(parent) if parent else []
        refs = raw.get("acquisitions", previous_refs)
        closure = self.evidence.refs(refs)
        refs = [list(ref) for ref in sorted({(ident(name), version) for name, version in refs})]
        paths, identities = self.acquisitions(refs, verify=True)
        if refs:
            self.checked_operation(row["spec"], paths)
        if parent is not None:
            require(refs == previous_refs, "sequential rounds retain the frozen acquisitions")
            previous = self.db.execute("SELECT family,cue,context,source FROM ru_harness_episodes WHERE id=?", (parent,)).fetchone()
            arms = self.arm_results(parent, rows, gates, verify=True) if previous else {}
            require(previous and tuple(previous)[:3] == (family, cue, context) and self.outcome(arms) == "both_reference_and_composition_accepted" and
                    arms["composition"]["task"] == reference and arms["composition"]["component"] == component,
                    "sequential round requires the previous accepted composition as reference")
        else:
            require(row["state"] == "queued", "enroll before executing the reference")
        source = previous["source"] if parent is not None else None
        if parent is None and identities:
            for item in self.db.execute("SELECT id FROM ru_harness_episodes WHERE cue=? AND context=? AND family<>? ORDER BY rowid DESC LIMIT 16",
                                        (cue, context, family)):
                if self.fresh_source(item["id"], identities, rows, gates):
                    source = item["id"]
                    break
        self.pin_acquisitions(row, closure, paths)
        self.db.execute("INSERT INTO ru_harness_episodes VALUES(?,?,?,?,?,?)", (name, family, cue, context, source, parent))
        self.db.execute("INSERT INTO ru_harness_arms VALUES(?,?,?,?,?,?)", (name, "reference", reference, component, "frozen baseline", row["digest"]))
        if refs:
            self.db.execute("INSERT INTO ru_harness_acquisitions VALUES(?,?)", (name, json_text(refs)))
        self.store.event(reference, "harness_enrolled", {"episode": name, "source": source, "parent": parent})
        return {"episode": name, "prior_episode": source}

    def executable(self, rows, name):
        row = rows.get(name)
        require(row and row["spec"]["argv"] is not None and row["spec"]["artifacts"], "probe must be a registered executable with a declared artifact")
        from scientific_discovery import Discovery
        require(name not in Discovery(self.store).development_exclusions(rows), "sealed evaluation is outside the Harness development lane")
        return row

    def stage(self, raw):
        keys(raw, "episode lane task component rationale", "executable probe")
        episode, task, component = (ident(raw.get(k)) for k in ("episode", "task", "component"))
        lane = raw.get("lane")
        require(lane in ARMS[1:], "choose invariant, domain, or composition")
        rationale = label(raw.get("rationale"), 420, "rationale")
        require(self.available(), "enroll a development episode first")
        rows = self.store.tasks()
        row = self.executable(rows, task)
        require(row["state"] == "queued", "freeze each arm before executing it")
        arms = self.arm_results(episode, rows, self.store.gates(), verify=True)
        require(lane not in arms and arms.get("reference", {}).get("state") == "succeeded", "a current completed reference is required")
        base = rows[arms["reference"]["task"]]["spec"]
        spec = row["spec"]
        refs = self.refs(episode)
        paths, _ = self.acquisitions(refs, verify=True)
        require(all(spec[k] == base[k] for k in ("resources", "gpu", "timeout", "cwd")) and (refs or spec["inputs"] == base["inputs"]),
                "arm differs from the frozen execution context")
        candidate = self.checked_operation(spec, paths) if refs else operation(spec, paths)
        probes = {which: arms[which] for which in ARMS[1:3] if which in arms}
        if lane == "composition":
            require(len(probes) == 2 and all(probe["state"] == "succeeded" for probe in probes.values()),
                    "composition requires both actual probe results")
            support = selected_probes(base, spec, probes, changed=candidate != arms["reference"]["operation"])
            require(support is not None, "a changed composition must depend on acceptance of its selected probes and keep reference dependencies")
            require(all(probes[which]["independently_accepted"] for which in support),
                    "selected probes require current independent acceptance")
        else:
            require(candidate != arms["reference"]["operation"] and component != arms["reference"]["component"],
                    "a candidate must change the executable operation, not just the output destination")
            require(all(candidate != probe["operation"] for probe in probes.values()), "probe operations must be distinct")
            require(spec["deps"] == base["deps"], "arm differs from the frozen execution context")
        self.pin_acquisitions(row, self.evidence.refs(refs), paths)
        self.db.execute("INSERT INTO ru_harness_arms VALUES(?,?,?,?,?,?)", (episode, lane, task, component, rationale, row["digest"]))
        self.store.event(task, "harness_arm_staged", {"episode": episode, "lane": lane, "component": component})
        return {"episode": episode, "lane": lane, "task": task}

    def transfer(self, raw):
        """Stage an authorized implementation on independently registered current inputs."""
        keys(raw, "episode task rationale knowledge", "prior operation transfer")
        episode, task = ident(raw.get("episode")), ident(raw.get("task"))
        report = self.inspect(episode)
        paths, identities = self.acquisitions(report["acquisitions"], verify=True)
        row = self.executable(self.store.tasks(), task)
        require(row["approved"], "the next operation must be approved and match the earlier executable and implementation files")
        operation = self.checked_operation(row["spec"], paths)
        shared = raw.get("knowledge")
        if shared is None:
            prior = report["experience"]
            require(prior, "no current prior operation was offered for this episode")
            require(operation == prior["operation"], "the next operation must be approved and match the earlier executable and implementation files")
        else:
            from research_knowledge import Knowledge, public_pin
            self.evidence.refs([shared])
            ref = [ident(shared[0]), shared[1]]
            pin = self.evidence.row(*ref).get("shared")
            require(pin, "select a linked shared method revision")
            prior = Knowledge(self.store).match_method(pin, cue=report["cue"], context=report["context"], identities=identities, operation=operation)
            visible = public_pin(pin)
        target = self.stage({"episode": episode, "task": task, "rationale": raw.get("rationale"),
                             "lane": "composition", "component": prior["component"]})
        event = {"episode": episode, "source": prior["episode"]}
        if shared is not None:
            self.evidence.bind(task, [ref])
            event["knowledge"] = visible
        self.store.event(task, "harness_transfer_staged", event)
        return {**target, "prior_episode": prior["episode"], **({"knowledge": visible[1:]} if shared is not None else {})}

    def next_work(self, raw, *, reserved=None):
        keys(raw, "episode seconds experience", "Harness development step")
        episode = ident(raw.get("episode"))
        seconds = bounded_int(raw.get("seconds"), 0, 604800, "remaining local seconds")
        use_experience = raw.get("experience", True)
        require(type(use_experience) is bool, "experience must be boolean")
        report = self.inspect(episode, use_experience=use_experience)
        arms = report["arms"]
        rows, gates = self.store.tasks(), self.store.gates()
        from scientific_discovery import Discovery
        excluded = Discovery(self.store).development_exclusions(rows)
        require(all(arm["task"] not in excluded for arm in arms.values()), "sealed evaluation lineage is outside the adaptive Harness lane")
        reference = arms["reference"]
        probes = ARMS[1:3]
        if reference["state"] != "succeeded":
            lanes = ["reference"]
        elif all(lane in arms and arms[lane]["state"] == "succeeded" for lane in probes):
            lanes = ["composition"] if "composition" in arms and arms["composition"]["supported_by"] is not None else []
        else:
            lanes = list(probes) if all(lane in arms for lane in probes) else []
        prior = None
        if use_experience and report["experience"] and lanes == list(probes):
            source = report["experience"]["episode"]
            old = self.arm_results(source, rows, gates, verify=True)
            selected = old["composition"]["supported_by"]
            comparable = all(arms[lane]["operation"] == old[lane]["operation"] for lane in probes)
            if len(selected) == 1 and comparable and all(arm["task"] not in excluded for arm in old.values()):
                other = next(lane for lane in lanes if lane != selected[0])
                name = old[other]["task"]
                rejection = gates.get((name, "evidence"))
                if (not old[other]["independently_accepted"] and rejection and rejection.get("science_protocol") and
                        gate_reason(self.store.project, rows[name], {"task": name, "require": "evidence"}, gates, verify=True) is None):
                    lanes.sort(key=lambda lane: lane != selected[0])
                    prior = {"episode": source, "preferred_lane": selected[0], "rejected_task": name,
                             "review_revision": rejection["revision"]}
        for lane in lanes:
            arm = arms[lane]
            row = rows[arm["task"]]
            queued = arm["state"] == "queued" or (row["id"] == reserved and arm["state"] == "running" and row["started"] is None)
            if (not queued or not row["approved"] or not local_process(row["spec"]) or
                    row["spec"]["timeout"] > seconds or input_error(self.store.project, row["spec"])):
                continue
            if not bindings(self.store, row, rows, gates, verify=True)[1]:
                return {"state": "selected", "episode": episode, "task": row["id"], "lane": lane,
                        "seconds": row["spec"]["timeout"], "experience": prior if prior and prior["preferred_lane"] == lane else None}
        return {"state": "no_executable_step", "episode": episode, "episode_state": report["state"]}

    def inspect(self, episode, *, use_experience=True):
        require(self.available(), "no development episodes are registered")
        episode = ident(episode)
        item = self.db.execute("SELECT * FROM ru_harness_episodes WHERE id=?", (episode,)).fetchone()
        require(item is not None, "unknown development episode")
        rows, gates = self.store.tasks(), self.store.gates()
        arms = self.arm_results(episode, rows, gates, verify=True)
        state, transfer = self.outcome(arms), "unobserved"
        experience = None
        refs = self.refs(episode)
        shared_transfer = None
        transfer_event = None
        if "composition" in arms and state != "execution_failed_or_invalidated":
            event = self.db.execute("""SELECT data FROM events
                WHERE task=? AND name='harness_transfer_staged' AND json_extract(data,'$.episode')=?
                ORDER BY seq DESC LIMIT 1""", (arms["composition"]["task"], episode)).fetchone()
            transfer_event = json.loads(event[0]) if event else None
            if transfer_event and "knowledge" in transfer_event:
                from research_knowledge import public_pin
                shared_transfer = public_pin(transfer_event["knowledge"])[1:]
                if state == "both_reference_and_composition_accepted":
                    transfer = ("same_operation" if arms["composition"]["operation"] == arms["reference"]["operation"] else
                                "shared_operation_executed_and_accepted")
        if use_experience and not shared_transfer and item["source"] and state != "execution_failed_or_invalidated":
            _, current_ids = self.acquisitions(refs)
            evidence = self.fresh_source(item["source"], current_ids, rows, gates)
            if evidence:
                experience = {"episode": item["source"], "task": evidence["task"], "component": evidence["component"],
                              "operation": evidence["operation"], "spec": evidence["spec"]}
                if state == "both_reference_and_composition_accepted":
                    current, baseline = arms["composition"]["operation"], arms["reference"]["operation"]
                    if current == baseline:
                        transfer = "same_operation"
                    elif current != evidence["operation"]:
                        transfer = "different_operation"
                    elif transfer_event and transfer_event["source"] == item["source"]:
                        transfer = "prior_operation_executed_and_accepted"
                    else:
                        transfer = "matching_operation_without_transfer"
        return {**dict(item), "acquisitions": refs, "arms": arms, "state": state, "transfer": transfer,
                "experience": experience, "shared_transfer": shared_transfer}
