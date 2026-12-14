import React from "react";
import { Button, Kicker } from "./atoms";

/**
 * MLTrainingTemplates — pre-defined ML training configurations.
 *
 * Each template is a plain config object whose field names match what
 * `MLTrainingForm` reads off its `source` prop (`label_type`, `arch`,
 * `worldview_id`, `alpha_signal_ids`, `universe`). Selecting a template
 * therefore opens the new-run composer with those fields pre-filled.
 *
 * These are intentionally minimal stubs — they pre-fill the target type
 * and architecture so the operator starts from a sensible base instead of
 * the cold default. Alpha selection / worldview remain the composer's own
 * defaults unless the template carries them.
 */
export const ML_TRAINING_TEMPLATES = [
  {
    id: "csm-lgbm-48h",
    name: "Cross-sectional momentum · LGBM",
    description:
      "Gradient-boosted cross-sectional ranker on a 48h forward-return target. A solid default starting point.",
    label_type: "fwd_ret_48h",
    arch: "lgbm",
  },
  {
    id: "reversal-xgb-24h",
    name: "Short-horizon reversal · XGBoost",
    description:
      "Robust gradient boosting on a 24h forward-return target for short-horizon, higher-frequency rebalancing.",
    label_type: "fwd_ret_24h",
    arch: "xgb",
  },
  {
    id: "trend-ensemble-168h",
    name: "Trend continuation · Ensemble",
    description:
      "Ensemble of all base models on a 168h (7d) forward-return target for slower, lower-turnover trend-following.",
    label_type: "fwd_ret_168h",
    arch: "ensem",
  },
];

/**
 * Human-readable label for a template's architecture / target. Falls back to
 * an em-dash rather than rendering `undefined` so the list never shows a
 * blank or NaN cell.
 */
function fieldOrDash(value) {
  return value === null || value === undefined || value === "" ? "—" : value;
}

/**
 * MLTrainingTemplatesModal — drawer-style picker listing the templates above.
 *
 * @param {{
 *   onClose: () => void,
 *   onUseTemplate: (template: object) => void,
 *   templates?: Array<object>,
 * }} props
 */
export default function MLTrainingTemplatesModal({
  onClose,
  onUseTemplate,
  templates = ML_TRAINING_TEMPLATES,
}) {
  const list = Array.isArray(templates) ? templates : [];

  return (
    <>
      <div className="drawer-backdrop" onClick={onClose} />
      <aside
        className="drawer"
        role="dialog"
        aria-label="Training templates"
        data-testid="ml-templates-drawer"
        style={{ width: "min(720px, 92vw)" }}
      >
        <header className="drawer-header">
          <div className="grow">
            <Kicker>Templates · ML Training</Kicker>
            <h2 style={{ fontSize: 20, fontWeight: 600, marginTop: 6 }}>
              Start from a template
            </h2>
            <div className="muted" style={{ fontSize: 12.5, marginTop: 4 }}>
              Pick a pre-defined configuration to pre-fill the new-run form.
              You can change everything afterwards.
            </div>
          </div>
          <button
            type="button"
            className="drawer-close"
            onClick={onClose}
            aria-label="Close"
          >
            ✕
          </button>
        </header>
        <div className="drawer-body">
          {list.length === 0 ? (
            <div className="muted" data-testid="ml-templates-empty">
              No templates available yet.
            </div>
          ) : (
            <div className="col gap-12" data-testid="ml-templates-list">
              {list.map((tpl) => (
                <div
                  key={tpl.id}
                  className="band"
                  data-testid={`ml-template-${tpl.id}`}
                >
                  <div className="band-body">
                    <div
                      className="row"
                      style={{
                        justifyContent: "space-between",
                        alignItems: "flex-start",
                        gap: 12,
                      }}
                    >
                      <div className="grow">
                        <div style={{ fontSize: 15, fontWeight: 600 }}>
                          {fieldOrDash(tpl.name)}
                        </div>
                        <div
                          className="muted"
                          style={{ fontSize: 12.5, marginTop: 4 }}
                        >
                          {fieldOrDash(tpl.description)}
                        </div>
                        <div
                          className="row gap-8 mono"
                          style={{ fontSize: 11, marginTop: 8, flexWrap: "wrap" }}
                        >
                          <span className="muted">
                            target: {fieldOrDash(tpl.label_type)}
                          </span>
                          <span className="muted">
                            arch: {fieldOrDash(tpl.arch)}
                          </span>
                        </div>
                      </div>
                      <Button
                        size="sm"
                        variant="primary"
                        data-testid={`ml-template-use-${tpl.id}`}
                        onClick={() => onUseTemplate(tpl)}
                      >
                        Use template
                      </Button>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </aside>
    </>
  );
}
