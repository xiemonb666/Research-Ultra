"""Measure scoped RKG search and graph reads against a deterministic synthetic corpus."""

import argparse
import json
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns, process_time_ns
import tracemalloc

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "assets/agent/research-ultra"))

from research_assets import Assets
from research_graph import Graph
from research_network import Network
from task_protocol import json_text

READER = "bench-reader"
PEER = "bench-peer"
UNGRANTED = "bench-ungranted"
PROJECTS = (READER, PEER, PEER, UNGRANTED)
SCOPES = ({"visibility": "private"}, {"visibility": "shared", "audience": [READER]},
          {"visibility": "private"}, {"visibility": "global"})
BROAD_QUERY = "重复对照"
UNICODE_BODY = "校准后的负对照保持一致。Δ = 0 🧪"
PAGE = 16


def node_id(index):
    return f"bench-node-{index:05d}"


def probe(index):
    return f"对照序列{index:04d}"


def seed(root, db, network_db, count):
    for name in dict.fromkeys(PROJECTS):
        directory = root / name
        directory.mkdir()
        with Network(network_db, directory, create=True) as network:
            assert network.enroll(name)["project"] == name
    with Network(network_db, root / READER) as network:
        network.grant(READER, PEER, {"knowledge"})

    for name in dict.fromkeys(PROJECTS):
        with (Assets(db, network_db, root / name, operator=True, create=True) as store,
              store.transaction(write=True, lock_grants=True)):
            graph = Graph(store)
            try:
                for channel, project in enumerate(PROJECTS):
                    if project != name:
                        continue
                    indices = range(channel, count, len(PROJECTS))
                    scope = SCOPES[channel]
                    for index in indices:
                        query = probe(index // len(PROJECTS))
                        # Inaccessible matches compete in every query and put the broad term in the title.
                        title = f"{query} {BROAD_QUERY if channel >= 2 else 'matched sample'}"
                        graph.create({"id": node_id(index), "kind": "experiment_result", "title": title,
                                      "summary": f"{BROAD_QUERY} relative to the matched reference.",
                                      "body": UNICODE_BODY, "tags": ["control"], **scope})
                    for index in indices:
                        target = index + len(PROJECTS)
                        if target >= count:
                            target = channel
                        graph.edge({"action": "create", "id": f"bench-edge-{index:05d}",
                                    "source": node_id(index), "target": node_id(target), "kind": "related_to",
                                    "reason": "Matched neighboring benchmark sample.", **scope})
            finally:
                graph.close()


def percentile_ms(samples, fraction):
    ordered = sorted(samples)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    return round((ordered[lower] + (ordered[min(lower + 1, len(ordered) - 1)] - ordered[lower]) *
                  (position - lower)) / 1e6, 3)


def measure(store, count, samples):
    # The fixture's allocation schedule independently specifies the readable node IDs.
    visible = {node_id(index) for index in range(count) if index % len(PROJECTS) < 2}
    selectors = [{"query": probe(index), "limit": PAGE} for index in range(samples)]
    families = {
        "ranked": ("search", selectors),
        "project_filtered": ("search", [{**data, "project": PEER} for data in selectors]),
        "broad": ("search", [{"query": BROAD_QUERY, "limit": PAGE}] * samples),
        "neighborhood": ("graph", [{"id": node_id(4 * index), "mode": "neighborhood", "depth": 1,
                                    "limit": PAGE} for index in range(samples)]),
    }
    results = {}
    for name, (operation, requests) in families.items():
        def query(data):
            return store.execute("rkg", operation, data)

        query(requests[0])
        wall_samples, cpu_samples, utf8_sizes, wire_sizes = [], [], [], []
        recovered = targets = 0
        for index, data in enumerate(requests):
            cpu_start, wall_start = process_time_ns(), perf_counter_ns()
            answer = query(data)
            wall_samples.append(perf_counter_ns() - wall_start)
            cpu_samples.append(process_time_ns() - cpu_start)

            records = answer["nodes"] if operation == "graph" else answer["records"]
            returned = {record["id"] for record in records}
            assert returned <= visible and len(returned) == len(records), (name, data, returned - visible)
            if name == "broad":
                assert len(records) == PAGE, (name, len(records))
            else:
                offset = 4 * index
                if name == "ranked":
                    expected = {node_id(offset), node_id(offset + 1)}
                elif name == "project_filtered":
                    expected = {node_id(offset + 1)}
                else:
                    ring_size = (count + 3) // 4
                    neighbors = {node_id(4 * ((index + delta) % ring_size)) for delta in (-1, 1)}
                    endpoints = {(edge["source"], edge["target"]) for edge in answer["edges"]}
                    assert endpoints == {(node_id(offset), node_id(4 * ((index + 1) % ring_size))),
                                         (node_id(4 * ((index - 1) % ring_size)), node_id(offset))}, endpoints
                    expected = {node_id(offset), *neighbors}
                targets += len(expected)
                recovered += len(expected & returned)
                assert returned == expected, (name, data, returned, expected)

            utf8_sizes.append(len(json.dumps(answer, ensure_ascii=False, separators=(",", ":")).encode("utf-8")))
            wire_sizes.append(len(json_text(answer).encode("utf-8")))

        # Measure Python allocations in a separate sample so tracing does not distort timings.
        tracemalloc.start()
        try:
            tracemalloc.reset_peak()
            query(requests[0])
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        results[name] = {"wall_p50_ms": percentile_ms(wall_samples, .5), "wall_p95_ms": percentile_ms(wall_samples, .95),
                         "cpu_p50_ms": percentile_ms(cpu_samples, .5), "cpu_p95_ms": percentile_ms(cpu_samples, .95),
                         "max_python_bytes": peak, "median_utf8_bytes": median(utf8_sizes),
                         "max_wire_bytes": max(wire_sizes), "recall": recovered / targets if targets else None,
                         "expected_matches": targets, "recovered_matches": recovered}

    detail = store.execute("rkg", "get", {"id": node_id(1), "version": 1})
    encoded = json.dumps(detail, ensure_ascii=False).encode("utf-8")
    assert json.loads(encoded)["body"] == UNICODE_BODY and UNICODE_BODY.encode("utf-8") in encoded, detail
    return results, len(encoded)


def benchmark(root, count, samples):
    db, network_db = root / "research-assets.sqlite", root / "collaboration.sqlite"
    started, seed_cpu = perf_counter_ns(), process_time_ns()
    seed(root, db, network_db, count)
    seed_cpu_ms = round((process_time_ns() - seed_cpu) / 1e6, 3)
    seed_wall_ms = round((perf_counter_ns() - started) / 1e6, 3)
    with Assets(db, network_db, root / READER, operator=True) as store:
        nodes = store.db.execute("SELECT count(*) FROM rkg_nodes").fetchone()[0]
        edges = store.db.execute("SELECT count(*) FROM rkg_edges").fetchone()[0]
        assert (nodes, edges) == (count, count), (nodes, edges)
        measurements, utf8_detail_bytes = measure(store, count, samples)

    with Network(network_db, root / READER) as network:
        network.grant(READER, PEER, set(), revoke=True)
    with Assets(db, network_db, root / READER, operator=True) as store:
        remaining = store.execute("rkg", "search", {"query": probe(0), "limit": PAGE})["records"]
        assert [record["id"] for record in remaining] == [node_id(0)], remaining
    return {"nodes": nodes, "edges": edges, "samples_per_operation": samples, "seed_cpu_ms": seed_cpu_ms,
            "seed_wall_ms": seed_wall_ms, "assets_database_bytes": db.stat().st_size,
            "query_engine": "in-process SQLite through the assets operation envelope",
            "memory_metric": "peak Python allocations from one separate traced query per operation",
            "utf8_detail_bytes": utf8_detail_bytes, "after_grant_revocation": len(remaining), "queries": measurements}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nodes", type=int, default=10_000, help="Corpus size, with one relationship per node")
    parser.add_argument("--samples", type=int, default=8, help="Repeated requests per query family")
    args = parser.parse_args()
    if not 64 <= args.nodes <= 10_000 or not 2 <= args.samples <= min(24, args.nodes // 4):
        parser.error("choose 64–10000 nodes and 2–24 samples, with four corpus rows per sample")
    with TemporaryDirectory(prefix="ru-assets-bench-") as directory:
        report = benchmark(Path(directory).resolve(), args.nodes, args.samples)
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
