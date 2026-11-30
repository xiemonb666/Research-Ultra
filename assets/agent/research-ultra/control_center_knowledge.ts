import { lstat, realpath } from "node:fs/promises";
import { isAbsolute, join } from "node:path";
import { withReadOnlyDb, type Source } from "./control_center_data";
import { checkoutFingerprint, ledgerIdentity, type EventSlice } from "./control_center_observation";

const identity = /^[a-z0-9][a-z0-9_-]{0,71}$/;
const types = ["finding", "theorem", "failure", "hypothesis", "mechanism", "diagnostic", "transfer", "literature",
	"open-question", "experiment", "evidence", "counterexample", "design-principle", "method", "opportunity"];

/** The shared authority supplies only audience-visible revision metadata to this reader. */
export async function knowledgeEvidence(path: string, root: string): Promise<Source<EventSlice>> {
	try {
		if (!isAbsolute(path) || !isAbsolute(root) || await realpath(path) !== path || !(await lstat(path)).isFile()) return { state: "unavailable" };
		let scope = checkoutFingerprint(root);
		const ledger = join(root, ".ru-tasks", "state.sqlite");
		try {
			if (await realpath(ledger) !== ledger || !(await lstat(ledger)).isFile()) return { state: "unavailable" };
			const bound = withReadOnlyDb(ledger, db => ledgerIdentity(db, root));
			if (bound.state !== "ready") return { state: "unavailable" };
			scope = bound.value ?? scope;
		} catch (error) {
			if ((error as NodeJS.ErrnoException).code !== "ENOENT") return { state: "unavailable" };
		}
		return withReadOnlyDb(path, db => {
			const member = db.query<{ id: string }, [string, string]>("SELECT id FROM projects WHERE scope=? AND path=?").get(scope, root);
			if (!member || !identity.test(member.id)) throw new Error("knowledge audience not established");
			const rows = db.query<{ id: string; version: number; owner: string; kind: string; current: number; at: number; withdrawal: number | null }, [string]>(`
				SELECT r.id,r.version,r.owner,r.kind,r.current,r.at,w.at AS withdrawal
				FROM audience a JOIN revisions r ON r.id=a.item AND r.version=a.version
				LEFT JOIN revisions w ON w.id=r.id AND w.owner=r.owner AND w.version=r.version+1 AND w.kind='withdrawn'
				WHERE a.project=? ORDER BY r.at DESC LIMIT 65`).all(member.id);
			const events: EventSlice["events"] = [];
			for (const row of rows.slice(0, 64)) {
				if (!identity.test(row.id) || !types.includes(row.kind) || !Number.isSafeInteger(row.version) || row.version < 1 || !Number.isFinite(row.at) || row.at <= 0) continue;
				const ref = `${row.id}@${row.version}`;
				const details = [row.owner === member.id ? "Published by this project" : "Published to this project’s audience",
					`Knowledge category: ${row.kind}`, "Publication metadata. Current source integrity and adoption require separate evidence."];
				events.push({ id: `skb:release:${ref}`, at: row.at * 1000, kind: "knowledge", source: "bank", label: `Knowledge release · ${ref}`,
					state: row.current === 1 ? "released" : row.withdrawal ? "withdrawn" : "superseded", link: `knowledge:${ref}`, details, level: "executed" });
				if (row.withdrawal && Number.isFinite(row.withdrawal)) events.push({ id: `skb:withdrawal:${ref}`, at: row.withdrawal * 1000,
					kind: "knowledge", source: "bank", label: `Knowledge withdrawal · ${ref}`, state: "withdrawn", link: `knowledge:${ref}`, details, level: "executed" });
			}
			return { events, capped: rows.length > 64 };
		});
	} catch (error) {
		return { state: (error as NodeJS.ErrnoException).code === "ENOENT" ? "unset" : "unavailable" };
	}
}
