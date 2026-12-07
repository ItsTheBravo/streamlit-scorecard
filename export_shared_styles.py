from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
from typing import Any, Mapping

from chart_builder import DEFAULT_THEME


def _theme_value(theme: Mapping[str, Any], key: str, fallback: str) -> str:
    value = theme.get(key, fallback)
    return str(value)


def shared_chart_container_css(*, theme: Mapping[str, Any]) -> str:
    surface = _theme_value(theme, "surface", str(DEFAULT_THEME["surface"]))
    grid = _theme_value(theme, "grid", str(DEFAULT_THEME["grid"]))
    return f"""
    .chart-grid {{
      display: grid;
      grid-template-columns: repeat(var(--page-columns), minmax(0, 1fr));
      grid-template-rows: repeat(var(--page-rows), minmax(0, 1fr));
      gap: 8px;
      flex: 1;
      min-height: 0;
    }}
    .chart-grid.dense {{
      gap: 6px;
    }}
    .chart-grid.table-centered {{
      display: flex;
      align-items: center;
      justify-content: center;
    }}
    .chart-card {{
      background: {surface};
      border: 1px solid {grid};
      border-radius: 10px;
      padding: 6px;
      min-height: 0;
      display: flex;
      overflow: hidden;
      flex-direction: column;
    }}
    .chart-grid.dense .chart-card {{
      padding: 4px;
    }}
    .table-centered .table-card {{
      width: 96%;
      height: 78%;
      max-height: 78%;
      flex: 0 0 auto;
      align-self: center;
    }}
    .chart-card.edge-to-edge {{
      background: transparent;
      border: 0;
      border-radius: 0;
      padding: 0;
    }}
    .chart-plot-wrap {{
      width: 100%;
      height: 100%;
      background: {surface};
      min-height: 0;
    }}
    .chart-plot-wrap > .plot-embed,
    .chart-plot-wrap > .chartjs-energy-line,
    .plot-embed > div,
    .chart-plot-wrap .plotly-graph-div {{
      width: 100% !important;
      height: 100% !important;
    }}
    .chart-plot-wrap .plot-container,
    .chart-plot-wrap .svg-container {{
      width: 100% !important;
      height: 100% !important;
    }}
    """


def periodic_summary_css(*, theme: Mapping[str, Any], kpi_min_height_px: int, call_value_font_size_px: int) -> str:
    delta_positive = _theme_value(theme, "delta_positive", str(DEFAULT_THEME["delta_positive"]))
    delta_negative = _theme_value(theme, "delta_negative", str(DEFAULT_THEME["delta_negative"]))
    delta_flat = _theme_value(theme, "delta_flat", str(DEFAULT_THEME["delta_flat"]))
    grid = _theme_value(theme, "grid", str(DEFAULT_THEME["grid"]))
    surface_soft = _theme_value(theme, "surface_soft", str(DEFAULT_THEME["surface_soft"]))
    accent = _theme_value(theme, "accent", str(DEFAULT_THEME["accent"]))
    muted_text = _theme_value(theme, "muted_text", str(DEFAULT_THEME["muted_text"]))
    text = _theme_value(theme, "text", str(DEFAULT_THEME["text"]))
    return f"""
    .delta-positive {{ color: {delta_positive}; }}
    .delta-negative {{ color: {delta_negative}; }}
    .delta-flat {{ color: {delta_flat}; }}
    .periodic-summary-card {{
      padding: 8px;
      background: transparent;
      border: 0;
    }}
    .periodic-summary-layout {{
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 10px;
      flex: 1;
      min-height: 0;
    }}
    .summary-metric-card {{
      border: 1px solid {grid};
      border-radius: 10px;
      padding: 10px 10px 12px 10px;
      background: {surface_soft};
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      text-align: center;
      gap: 6px;
      min-height: {int(kpi_min_height_px) + 90}px;
    }}
    .summary-icon {{
      display: flex;
      align-items: center;
      justify-content: center;
      height: 62px;
      color: {accent};
    }}
    .summary-icon svg {{
      width: 58px;
      height: 58px;
      stroke: currentColor;
      fill: none;
      stroke-width: 2.6;
      stroke-linecap: round;
      stroke-linejoin: round;
    }}
    .summary-value {{
      color: {text};
      font-size: {int(call_value_font_size_px) + 22}px;
      line-height: 1.06;
      font-weight: 800;
      white-space: nowrap;
    }}
    .summary-support-text {{
      color: {muted_text};
      font-size: {max(10, int(call_value_font_size_px) - 6)}px;
      line-height: 1.15;
      min-height: 1.15em;
    }}
    .summary-title {{
      color: {accent};
      font-size: {int(call_value_font_size_px) + 7}px;
      line-height: 1.1;
      font-weight: 700;
      margin-top: 2px;
    }}
    .summary-delta {{
      font-size: {max(10, int(call_value_font_size_px) - 4)}px;
      line-height: 1.2;
      font-weight: 700;
      min-height: 1.2em;
      white-space: nowrap;
    }}
    .summary-metric-card.metric-space .summary-icon,
    .summary-metric-card.metric-space .summary-title {{
      color: {delta_positive};
    }}
    .summary-metric-card.metric-distribution .summary-icon,
    .summary-metric-card.metric-distribution .summary-title {{
      color: {delta_negative};
    }}
    .summary-metric-card.metric-cases .summary-icon,
    .summary-metric-card.metric-cases .summary-title {{
      color: {accent};
    }}
    .summary-distribution-values {{
      display: flex;
      flex-direction: column;
      gap: 2px;
      min-height: 0;
    }}
    .summary-distribution-value-row {{
      color: {text};
      font-size: {int(call_value_font_size_px) + 8}px;
      line-height: 1.03;
      font-weight: 800;
      white-space: nowrap;
    }}
    .summary-distribution-deltas {{
      display: flex;
      flex-direction: column;
      gap: 2px;
      margin-top: 2px;
      width: 100%;
    }}
    .summary-distribution-deltas .summary-delta {{
      font-size: {max(9, int(call_value_font_size_px) - 6)}px;
      white-space: nowrap;
    }}
    .summary-footnote {{
      color: {muted_text};
      font-size: {max(9, int(call_value_font_size_px) - 7)}px;
      line-height: 1.2;
      margin-bottom: 2px;
    }}
    """


CHART_JS_VENDOR_PATH = Path(__file__).resolve().parent / "files" / "vendor" / "chart.umd.min.js"


@lru_cache(maxsize=1)
def load_chart_js_source() -> str:
    if not CHART_JS_VENDOR_PATH.exists():
        raise RuntimeError(f"Vendored Chart.js asset is missing: {CHART_JS_VENDOR_PATH}")
    source = CHART_JS_VENDOR_PATH.read_text(encoding="utf-8")
    if not source.strip():
        raise RuntimeError(f"Vendored Chart.js asset is empty: {CHART_JS_VENDOR_PATH}")
    return source.replace("</script", r"<\/script")


def energy_availability_chartjs_css(*, theme: Mapping[str, Any]) -> str:
    border = _theme_value(theme, "grid", str(DEFAULT_THEME["grid"]))
    text = _theme_value(theme, "text", str(DEFAULT_THEME["text"]))
    muted_text = _theme_value(theme, "muted_text", str(DEFAULT_THEME["muted_text"]))
    surface = _theme_value(theme, "surface", str(DEFAULT_THEME["surface"]))
    surface_soft = _theme_value(theme, "surface_soft", str(DEFAULT_THEME["surface_soft"]))
    background = _theme_value(theme, "background", str(DEFAULT_THEME["background"]))
    accent_subtle = _theme_value(theme, "accent_subtle", str(DEFAULT_THEME["accent_subtle"]))
    return f"""
    .chartjs-plot-wrap {{
      background: transparent;
    }}
    .chartjs-energy-line {{
      position: relative;
      width: 100%;
      height: 100%;
      min-height: 0;
      overflow: hidden;
      border: 1px solid {border};
      border-radius: 8px;
      background: linear-gradient(180deg, {surface} 0%, {accent_subtle} 52%, {surface_soft} 78%, {background} 100%);
    }}
    .chartjs-energy-line canvas {{
      width: 100% !important;
      height: 100% !important;
      display: block;
    }}
    .chartjs-energy-line[data-chartjs-state="error"]::after {{
      content: "Chart.js render error";
      position: absolute;
      left: 8px;
      right: 8px;
      top: 8px;
      color: {text};
      background: {surface_soft};
      border: 1px solid {border};
      border-radius: 6px;
      font-size: 11px;
      line-height: 1.3;
      padding: 4px 6px;
    }}
    .chartjs-energy-line[data-chartjs-state="pending"]::before {{
      content: "Loading chart...";
      position: absolute;
      right: 8px;
      bottom: 8px;
      color: {muted_text};
      font-size: 10px;
      line-height: 1.2;
      letter-spacing: 0.1px;
    }}
    """


def energy_availability_chartjs_bootstrap_js() -> str:
    return """
    <script id="chartjs-energy-bootstrap">
    (() => {
      const chartCards = Array.from(document.querySelectorAll("[data-chartjs-line='energy-availability']"));
      window.__chartjs_expected = chartCards.length;
      window.__chartjs_rendered = 0;
      window.__chartjs_ready = chartCards.length === 0;
      window.__chartjs_error = "";

      if (!chartCards.length) {
        return;
      }

      const percentLabel = (value) => `${(Number(value) * 100).toFixed(1)}%`;

      const parsePayload = (card) => {
        const rawPayload = card.getAttribute("data-chartjs-payload");
        if (!rawPayload) {
          window.__chartjs_error = "Missing data-chartjs-payload attribute.";
          card.setAttribute("data-chartjs-state", "error");
          return null;
        }
        try {
          return JSON.parse(rawPayload);
        } catch (_error) {
          window.__chartjs_error = "Invalid JSON in data-chartjs-payload.";
          card.setAttribute("data-chartjs-state", "error");
          return null;
        }
      };

      const chartAreaBackgroundPlugin = {
        id: "chartAreaBackgroundPlugin",
        beforeDraw(chart, _args, options) {
          if (options.enabled === false) return;
          const area = chart.chartArea;
          if (!area) {
            return;
          }
          const context = chart.ctx;
          const gradient = context.createLinearGradient(0, area.top, 0, area.bottom);
          gradient.addColorStop(0, options.topColor);
          gradient.addColorStop(0.55, options.midColor);
          gradient.addColorStop(1, options.bottomColor);
          context.save();
          context.fillStyle = gradient;
          context.fillRect(area.left, area.top, area.right - area.left, area.bottom - area.top);
          context.restore();
        },
      };

      const firstLastValueLabelPlugin = {
        id: "firstLastValueLabelPlugin",
        afterDatasetsDraw(chart, _args, options) {
          const dataset = chart.data.datasets[0];
          if (!dataset || !Array.isArray(dataset.data) || dataset.data.length === 0) {
            return;
          }
          const meta = chart.getDatasetMeta(0);
          if (!meta || !Array.isArray(meta.data) || meta.data.length === 0) {
            return;
          }
          const firstIndex = 0;
          const lastIndex = meta.data.length - 1;
          const indexes = options.labelStrategy === "all"
            ? meta.data.map((_point, index) => index)
            : options.labelStrategy === "none" ? []
            : firstIndex === lastIndex ? [firstIndex] : [firstIndex, lastIndex];
          const context = chart.ctx;
          context.save();
          context.fillStyle = options.labelColor;
          context.font = options.labelFont || "700 11px Inter, Segoe UI, Arial, sans-serif";
          context.textAlign = "center";
          context.textBaseline = "bottom";
          for (const idx of indexes) {
            const point = meta.data[idx];
            if (dataset.data[idx] === null || dataset.data[idx] === undefined) continue;
            const rawValue = Number(dataset.data[idx]);
            if (!point || !Number.isFinite(rawValue)) {
              continue;
            }
            context.fillText(percentLabel(rawValue), point.x, point.y - 7);
          }
          context.restore();
        },
      };

      const buildChart = (card) => {
        const payload = parsePayload(card);
        if (!payload) {
          return false;
        }
        const canvas = card.querySelector("canvas");
        if (!canvas) {
          window.__chartjs_error = "Missing canvas for Chart.js render.";
          card.setAttribute("data-chartjs-state", "error");
          return false;
        }
        const labels = Array.isArray(payload.labels) ? payload.labels.map((item) => String(item)) : [];
        const values = Array.isArray(payload.values) ? payload.values.map((item) => item === null ? null : Number(item)) : [];
        const context = canvas.getContext("2d");
        if (!context) {
          window.__chartjs_error = "Unable to get 2D context for Chart.js render.";
          card.setAttribute("data-chartjs-state", "error");
          return false;
        }
        new window.Chart(context, {
          type: "line",
          data: {
            labels,
            datasets: [
              {
                data: values,
                borderColor: payload.lineColor,
                borderWidth: payload.w37 ? 3.2 : 2.6,
                pointRadius: payload.w37 ? 4 : 3.2,
                pointHoverRadius: payload.w37 ? 4 : 3.2,
                pointBackgroundColor: payload.w37 ? payload.labelColor : payload.pointColor,
                pointBorderColor: payload.w37 ? payload.lineColor : payload.pointColor,
                pointBorderWidth: payload.w37 ? 2 : 1,
                tension: payload.w37 ? 0 : 0.24,
                spanGaps: false,
                fill: payload.w37 ? "origin" : false,
                backgroundColor: (context) => {
                  const area = context.chart.chartArea;
                  const startColor = payload.fillStart || payload.gradientMidColor;
                  const endColor = payload.fillEnd || payload.gradientBottomColor;
                  if (!area) return endColor;
                  const gradient = context.chart.ctx.createLinearGradient(0, area.top, 0, area.bottom);
                  gradient.addColorStop(0, startColor);
                  gradient.addColorStop(1, endColor);
                  return gradient;
                },
              },
            ],
          },
          options: {
            animation: false,
            responsive: true,
            maintainAspectRatio: false,
            layout: {
              padding: payload.w37 ? {top:28, right:20, bottom:10, left:20} : { top: 16, right: 10, bottom: 8, left: 6 },
            },
            plugins: {
              legend: { display: false },
              tooltip: {
                displayColors: false,
                callbacks: {
                  label: (tooltipItem) => `Availability ${percentLabel(tooltipItem.parsed.y)}`,
                },
              },
              chartAreaBackgroundPlugin: {
                enabled: !payload.w37,
                topColor: payload.gradientTopColor,
                midColor: payload.gradientMidColor,
                bottomColor: payload.gradientBottomColor,
              },
              firstLastValueLabelPlugin: {
                labelColor: payload.labelColor,
                labelFont: payload.labelFont,
                labelStrategy: payload.labelStrategy,
              },
            },
            scales: {
              x: {
                offset: !!payload.w37,
                grid: { display: false },
                border: { display: !!payload.w37, color: payload.gridColor },
                ticks: {
                  color: payload.axisColor,
                  maxRotation: 0,
                  autoSkip: false,
                  font: { size: payload.tickFontSize, family: payload.fontFamily, weight: payload.w37 ? "400" : "600" },
                },
              },
              y: {
                display: payload.showYAxis !== false,
                min: payload.yMin === null ? undefined : payload.yMin,
                max: payload.yMax === null ? undefined : payload.yMax,
                border: { display: false },
                grid: { color: payload.gridColor },
                ticks: {
                  color: payload.axisColor,
                  stepSize: 0.2,
                  font: { size: 10, weight: "600" },
                  callback: (value) => `${Math.round(Number(value) * 100)}%`,
                },
              },
            },
          },
          plugins: [chartAreaBackgroundPlugin, firstLastValueLabelPlugin],
        });
        card.setAttribute("data-chartjs-state", "rendered");
        return true;
      };

      const tryRender = () => {
        if (!window.Chart) {
          return false;
        }
        if (window.__reportPreview && window.__scheduleReportRender) {
          for (const card of chartCards) {
            if (card.dataset.scheduled === "true") continue;
            card.dataset.scheduled = "true";
            window.__scheduleReportRender(card, () => {
              if (!buildChart(card)) throw new Error(window.__chartjs_error || "Chart.js rendering failed.");
              window.__chartjs_rendered = chartCards.filter(item => item.getAttribute("data-chartjs-state") === "rendered").length;
              window.__chartjs_ready = window.__chartjs_rendered === window.__chartjs_expected;
            });
          }
          return true;
        }
        for (const card of chartCards) {
          if (card.getAttribute("data-chartjs-state") === "rendered") {
            continue;
          }
          if (!buildChart(card)) {
            return false;
          }
        }
        window.__chartjs_rendered = chartCards.filter((card) => card.getAttribute("data-chartjs-state") === "rendered").length;
        window.__chartjs_ready = window.__chartjs_rendered === window.__chartjs_expected;
        return window.__chartjs_ready;
      };

      const timeoutMs = 30000;
      const startedAt = Date.now();
      const tick = () => {
        if (window.__chartjs_error) {
          return;
        }
        if (tryRender()) {
          return;
        }
        if (Date.now() - startedAt > timeoutMs) {
          if (!window.Chart) {
            window.__chartjs_error = "Chart.js failed to load before timeout.";
          } else {
            window.__chartjs_error = `Rendered ${window.__chartjs_rendered}/${window.__chartjs_expected} Chart.js cards before timeout.`;
          }
          window.__chartjs_ready = false;
          return;
        }
        setTimeout(tick, 60);
      };

      tick();
    })();
    </script>
    """


def report_render_bootstrap_js(*, preview: bool = False) -> str:
    return """
    <script id="report-render-scheduler">
    (() => {
      window.__reportPreview = PREVIEW_MODE;
      window.__reportRenderErrors = [];
      window.__reportRenderPromises = [];
      const deferred = [];
      window.__scheduleReportRender = (element, draw) => {
        let started = false;
        let resolveJob, rejectJob;
        const promise = new Promise((resolve, reject) => {resolveJob = resolve; rejectJob = reject;});
        promise.catch(error => {
          window.__reportRenderErrors.push(String(error));
          console.error("Scorecard rendering failed", error);
        });
        window.__reportRenderPromises.push(promise);
        const start = () => {
          if (started) return;
          started = true;
          Promise.resolve().then(draw).then(resolveJob, rejectJob);
        };
        deferred.push(start);
        if (window.__reportPreview && window.IntersectionObserver) {
          const observer = new IntersectionObserver(entries => {
            if (entries.some(entry => entry.isIntersecting)) {observer.disconnect(); start();}
          }, {rootMargin:"900px 0px"});
          observer.observe(element);
        } else start();
        return promise;
      };
      window.__forceReportRender = () => deferred.forEach(start => start());
      if (window.Plotly && typeof window.Plotly.newPlot === "function") {
        const render = window.Plotly.newPlot.bind(window.Plotly);
        window.Plotly.newPlot = (target, ...args) => {
          const element = typeof target === "string" ? document.getElementById(target) : target;
          return window.__scheduleReportRender(element, () => render(target, ...args));
        };
      }
    })();
    </script>
    """.replace("PREVIEW_MODE", json.dumps(preview))
