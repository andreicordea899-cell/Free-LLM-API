import { mergeSettings, type AppSettings } from '../core/settings.js';
import type { ScanResult } from '../core/scanner.js';
import type { Outcome } from '../core/outcome.js';
import type { Signal } from '../core/types.js';

const K = {
  settings: 'fsb.settings.v1',
  lastScan: 'fsb.lastScan.v1',
  journal: 'fsb.journal.v1',
  disclaimer: 'fsb.disclaimer.v1',
};

export interface JournalEntry {
  id: string; // symbol|side|time
  exchange: string;
  signal: Signal & { tickSize: number };
  outcome?: Outcome;
  checkedAt?: number;
}

function read<T>(key: string, fallback: T): T {
  try {
    const raw = localStorage.getItem(key);
    return raw ? (JSON.parse(raw) as T) : fallback;
  } catch {
    return fallback;
  }
}

function write(key: string, value: unknown) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    /* storage full or disabled — the app still works for this session */
  }
}

export const store = {
  loadSettings: (): AppSettings => mergeSettings(read(K.settings, null)),
  saveSettings: (s: AppSettings) => write(K.settings, s),
  loadLastScan: (): ScanResult | null => read<ScanResult | null>(K.lastScan, null),
  saveLastScan: (r: ScanResult) => write(K.lastScan, r),
  loadJournal: (): JournalEntry[] => read<JournalEntry[]>(K.journal, []),
  saveJournal: (j: JournalEntry[]) => write(K.journal, j.slice(0, 200)),
  disclaimerAccepted: (): boolean => read(K.disclaimer, false),
  acceptDisclaimer: () => write(K.disclaimer, true),
};

export function journalId(s: Signal): string {
  return `${s.symbol}|${s.side}|${s.time}`;
}
