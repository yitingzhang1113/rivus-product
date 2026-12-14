// Shared helpers used by MLTrainingView and its extracted sub-components.
// Extracted as a single source of truth so MLTrainingProgress, MLTrainingForm,
// and MLTrainingResults all share the same status/format/derivation logic.

// Map raw backend job statuses → canonical StatusPill statuses.
export const STATUS_MAP = {
  queued: "queued",
  pending: "queued",
  running: "training",
  training: "training",
  evaluating: "evaluating",
  done: "complete",
  complete: "complete",
  completed: "complete",
  deployed: "deployed",
  failed: "failed",
  error: "failed",
  cancelled: "failed",
  interrupted: "interrupted",
  archived: "archived",
};

export function canonStatus(raw, job) {
  const _INTERRUPTED_SENTINEL = "server restarted while job was running";
  if ((job?.error || "").includes(_INTERRUPTED_SENTINEL)) return "interrupted";
  return STATUS_MAP[raw] || "draft";
}

export function isRunning(job) {
  const s = canonStatus(job?.status ?? job, job);
  return s === "queued" || s === "training" || s === "evaluating";
}

export function formatStartedShort(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  // e.g. "May 15 11:00:42" — compact for active-strip / row chips.
  return d.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

export function formatElapsed(iso, nowMs) {
  if (!iso) return "—";
  const start = new Date(iso).getTime();
  if (Number.isNaN(start)) return "—";
  const secs = Math.max(0, Math.floor((nowMs - start) / 1000));
  const h = Math.floor(secs / 3600);
  const m = Math.floor((secs % 3600) / 60);
  const s = secs % 60;
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m ${s}s`;
  return `${s}s`;
}

export function formatNum(v, digits = 3) {
  if (v == null || v === "") return "—";
  const n = Number(v);
  if (Number.isNaN(n)) return "—";
  return n.toFixed(digits);
}

export function formatJobError(error, fallback = "Run failed") {
  const raw = String(error || "").trim();
  if (!raw) return fallback;
  if (/Rivus request timed out after \d+ms/i.test(raw)) {
    return "The request took too long. Retry once Rivus finishes loading the latest ML jobs.";
  }
  if (/Rivus poll is backing off/i.test(raw)) {
    return "Rivus is still catching up. Retry shortly.";
  }
  if (/Rivus (?:background )?request queue is full/i.test(raw)) {
    return "Rivus is handling several requests. Retry shortly.";
  }
  if (/includes alpha-pool features but has no alpha_pool_entries list/i.test(raw)) {
    return "Alpha-pool feature metadata is missing for this ML run.";
  }
  if (/worker dispatch failed:.*RIVUS_INTERNAL_SERVICE_TOKEN/i.test(raw)) {
    return "Worker authentication was not configured for this run.";
  }
  if (
    /worker dispatch failed:.*(?:Worker unreachable|Server disconnected without sending a response|timed out)/i.test(
      raw,
    )
  ) {
    return "The compute worker was unreachable for this run.";
  }
  const cleaned = raw
    .replace(/\b(?:[A-Za-z_]\w*\.){2,}[A-Z][A-Za-z0-9_]*(?:Error|Exception)?:\s*/g, "")
    .replace(/\b(?:[A-Za-z_]\w*\.){2,}[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*/g, "internal component")
    .replace(/\s+/g, " ")
    .trim();
  return cleaned || fallback;
}

export function getValIc(job) {
  if (!job) return null;
  const candidates = [
    job.val_ic,
    job.metrics?.val_ic,
    job.oos_ic,
    job.metrics?.oos_ic,
    job.ic,
    job.metrics?.ic,
    job.best_val_ic,
    job.metrics?.best_val_ic,
  ];
  for (const c of candidates) {
    if (c != null && Number.isFinite(Number(c))) return Number(c);
  }
  const pm = job.prediction_stats?.mean;
  if (pm != null && Number.isFinite(Number(pm))) return Number(pm);
  return null;
}

export function getIcir(job) {
  if (!job) return null;
  if (job.icir != null && Number.isFinite(Number(job.icir))) return Number(job.icir);
  const ps = job.prediction_stats;
  if (ps?.mean != null && ps?.std != null && ps.std > 0) {
    return Number(ps.mean) / Number(ps.std);
  }
  return null;
}

export function getRankIc(job) {
  if (!job) return null;
  if (job.rank_ic != null && Number.isFinite(Number(job.rank_ic))) return Number(job.rank_ic);
  return null;
}

export function getHitRate(job) {
  if (!job) return null;
  if (job.hit_rate != null && Number.isFinite(Number(job.hit_rate))) return Number(job.hit_rate);
  return null;
}

export function foldProgress(job) {
  if (!job) return { current: 0, total: null };
  if (Number.isFinite(job.current_fold) && Number.isFinite(job.total_folds)) {
    return { current: job.current_fold, total: job.total_folds };
  }
  if (Array.isArray(job.fold_history) && Number.isFinite(job.total_folds)) {
    return { current: job.fold_history.length, total: job.total_folds };
  }
  if (Array.isArray(job.fold_history)) {
    return {
      current: job.fold_history.length,
      total: job.fold_history.length,
    };
  }
  return { current: 0, total: null };
}

export function progressPct(job) {
  const p = foldProgress(job);
  if (p.total == null || p.total === 0) return 0;
  return Math.round((p.current / p.total) * 100);
}

export function formatStartedAt(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

// Build the validation-loss series strictly from `job.fold_history` /
// `job.loss_curve`. Returns [] when the backend has not yet emitted the series.
export function lossCurveFromJob(job) {
  if (!job) return [];
  if (Array.isArray(job.loss_curve)) {
    return job.loss_curve
      .map((p, i) => {
        if (p && typeof p === "object" && "v" in p) {
          return { t: p.t ?? i, v: Number(p.v) };
        }
        if (typeof p === "number") return { t: i, v: p };
        return null;
      })
      .filter((p) => p !== null && Number.isFinite(p.v));
  }
  if (Array.isArray(job.fold_history)) {
    return job.fold_history
      .map((fold, i) => {
        const v =
          fold?.val_loss ??
          fold?.validation_loss ??
          fold?.loss ??
          null;
        return v == null ? null : { t: i, v: Number(v) };
      })
      .filter((p) => p !== null && Number.isFinite(p.v));
  }
  return [];
}

export function valIcCurveFromJob(job) {
  if (!job || !Array.isArray(job.fold_history)) return [];
  return job.fold_history
    .map((fold, i) => {
      const v = fold?.val_ic ?? fold?.ic ?? null;
      return v == null ? null : { t: i, v: Number(v) };
    })
    .filter((p) => p !== null && Number.isFinite(p.v));
}

const _FAMILY_PREFIXES = [
  ["vol-", "Volatility"],
  ["mom-", "Momentum"],
  ["csm-", "Cross-sectional"],
  ["cs-", "Cross-sectional"],
  ["basis-", "Cross-sectional"],
  ["micro-", "Microstructure"],
  ["flow-", "Microstructure"],
  ["funding-", "Funding"],
  ["ret-", "Returns"],
];

export function familyFor(name) {
  if (!name) return "—";
  const s = String(name).toLowerCase();
  for (const [prefix, family] of _FAMILY_PREFIXES) {
    if (s.startsWith(prefix) || s.includes(`-${prefix}`)) return family;
  }
  return "Other";
}

export function featureImportanceFromJob(job, topN = 8) {
  if (!job) return [];
  let rows = null;
  if (Array.isArray(job.feature_importance)) {
    rows = job.feature_importance.map((r) => ({
      name: r.name ?? r.id ?? r.feature ?? "—",
      importance: Number(r.importance ?? r.pct ?? r.weight ?? 0),
      family: r.family ?? null,
      fresh: Boolean(r.fresh ?? r.is_new ?? false),
    }));
  } else if (job.feature_importance && typeof job.feature_importance === "object") {
    rows = Object.entries(job.feature_importance).map(([k, v]) => ({
      name: String(k),
      importance: Number(v) || 0,
      family: null,
      fresh: false,
    }));
  } else if (Array.isArray(job.top_features)) {
    rows = job.top_features.map((r) => ({
      name: r.name ?? r.id ?? "—",
      importance: Number(r.importance ?? 0),
      family: r.family ?? null,
      fresh: Boolean(r.fresh ?? false),
    }));
  }
  if (!rows) return [];
  return rows
    .filter((r) => Number.isFinite(r.importance) && r.importance !== 0)
    .sort((a, b) => b.importance - a.importance)
    .slice(0, topN)
    .map((r) => ({ ...r, family: r.family || familyFor(r.name) }));
}
