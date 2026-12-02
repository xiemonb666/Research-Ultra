import type { Section, Tone } from "./control_center_view";

export interface PanelItem {
	id: string;
	parent?: string;
	label: string;
	subtitle?: string;
	detail?: Section[];
	/** Already-disclosable alternate names and exact identities used by quick search. */
	search?: string;
	task?: string;
	agent?: string;
	timeline?: string;
	replyTo?: string;
	queue?: { wave: string; task?: string; pending?: { rank: number; priority: number; canWithdraw: boolean } };
	tone?: Tone;
	wrapLabel?: boolean;
	initialOpen?: boolean;
}

export interface PanelBrowser {
	sections: Section[];
	rows: readonly PanelItem[];
	empty: string;
	hint: string;
	stacked?: boolean;
}
