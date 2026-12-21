/** Shapes returned by /platform/reports (core/reports/builder.py on the back end). */

export interface LeaderboardRow {
  rank: number;
  model: string;
  algorithm_id?: string | null;
  tier?: string | null;
  is_best: boolean;
  is_baseline?: boolean;
  status: string;
  error_message?: string | null;
  primary_metric: string;
  primary_metric_label: string;
  score: number | null;
  cv_mean: number | null;
  cv_std: number | null;
  fit_time_sec: number | null;
}

export interface ImportanceGroup {
  feature: string;
  share: number;
  parts: { level: string; share: number }[];
}

export interface ReportContext {
  dataset_name: string;
  display_name: string;
  rows: number | null;
  cols: number | null;
  missing: number | null;
  duplicates: number | null;
  outliers: number | null;
  working_set: { sampled?: boolean; rows?: number; source_rows?: number };
  target: string | null;
  problem_type: string | null;
  primary_metric: string | null;
  primary_metric_label: string;
  best_model: string | null;
  best: LeaderboardRow | null;
  holdout: Record<string, unknown> & {
    accuracy?: number;
    f1_score?: number;
    roc_auc?: number;
    pr_auc?: number;
    precision?: number;
    recall?: number;
    r2?: number;
    rmse?: number;
    mae?: number;
    n_samples?: number;
    confusion_matrix?: number[][];
    class_labels?: string[];
  };
  baseline_rate: number | null;
  leaderboard: LeaderboardRow[];
  attribution_method: string;
  attribution_label: string;
  importance_groups: ImportanceGroup[];
  cleaning: {
    numeric_coercions: Record<string, { blank_to_missing?: number; unparseable_to_missing?: number }>;
    identifier_columns: string[];
    imputation: Record<string, { method?: string; filled?: number; reason?: string }>;
  };
  findings: string[];
  limitations: string[];
  formats: string[];
}

export const fmt = (v: unknown, digits = 3): string => {
  const n = typeof v === 'number' ? v : Number(v);
  if (v === null || v === undefined || !Number.isFinite(n)) return 'n/a';
  // Errors in the target's own units (RMSE, MAE) read better short.
  return Math.abs(n) >= 100 ? n.toLocaleString(undefined, { maximumFractionDigits: 1 }) : n.toFixed(digits);
};

export const pct = (v: unknown, digits = 1): string => {
  const n = typeof v === 'number' ? v : Number(v);
  return v === null || v === undefined || !Number.isFinite(n) ? 'n/a' : `${(n * 100).toFixed(digits)}%`;
};
