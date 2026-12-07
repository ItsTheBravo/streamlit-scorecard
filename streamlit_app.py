from __future__ import annotations

import os
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from scorecard_theme import DEFAULT_THEME, theme_for_profile
import data_layer as _data_layer
from deck_contracts import audit_layout, get_reference_deck_contract
from report_profiles import REPORT_PROFILES
from report_runtime import (
    canonical_options, file_version, rendering_version, report_context_key,
    require_current_implementation, source_issues,
)

DashboardFilters = _data_layer.DashboardFilters
PowerBIConfig = _data_layer.PowerBIConfig
clear_distribution_week_locks = _data_layer.clear_distribution_week_locks
SUPPORTS_DISTRIBUTION_WEEK_LOCK = True


def _normalize_multi_selection(selected: list[str], all_values: list[str]) -> tuple[str, ...]:
    if not selected:
        return ()
    if len(selected) == len(all_values):
        return ()
    return tuple(sorted(selected))


def _space_provenance_frame(tidy_df: pd.DataFrame) -> pd.DataFrame:
    required_columns = {"metric", "period", "value", "numerator", "denominator"}
    if tidy_df.empty or not required_columns.issubset(tidy_df.columns):
        return pd.DataFrame()

    scoped = tidy_df[tidy_df["metric"] == "Share of Shelf %"].copy()
    if scoped.empty:
        return pd.DataFrame()

    for column_name in ("value", "numerator", "denominator", "model_average", "target_value"):
        if column_name in scoped.columns:
            scoped[column_name] = pd.to_numeric(scoped[column_name], errors="coerce")
    scoped["calculated_ratio"] = scoped["numerator"] / scoped["denominator"]

    output_columns = [
        "period",
        "fascia",
        "numerator",
        "denominator",
        "calculated_ratio",
        "value",
        "model_average",
        "target_value",
    ]
    available_columns = [column_name for column_name in output_columns if column_name in scoped.columns]
    return scoped[available_columns].sort_values(["period", "fascia"], kind="stable").reset_index(drop=True)


def _render_deck_contract_status(
    *,
    pages: list[dict[str, Any]],
    selected_channel: str,
    active_filters: DashboardFilters,
    reference_profile: str | None = None,
) -> None:
    channel_key = "grocery" if selected_channel.strip().lower() == "grocery" else "convenience"
    cadence_key = "period" if active_filters.period and not active_filters.week else "weekly"
    try:
        contract = get_reference_deck_contract(
            channel=channel_key, cadence=cadence_key, reference_profile=reference_profile
        )
    except ValueError as error:
        st.caption(f"Reference deck parity: {error}")
        return

    selected_retailers = {badge.upper() for badge in active_filters.badges}.intersection(("RETAILER_A", "RETAILER_E"))
    if channel_key == "grocery" and selected_retailers:
        contract = replace(contract, pages=tuple(
            page for page in contract.pages if page.retailer is None or page.retailer in selected_retailers
        ))
    audit = audit_layout(pages, contract)
    status_text = "passed" if audit.matches else "gaps found"
    st.caption(
        f"Reference specification checks: {status_text} "
        f"({audit.actual_count}/{audit.expected_count} pages; {contract.reference_file}). "
        "This is not a data or visual-parity sign-off."
    )
    if audit.matches:
        return

    with st.expander("Reference deck parity gaps"):
        if audit.missing_page_ids:
            st.write("Missing pages: " + ", ".join(audit.missing_page_ids))
        if audit.unexpected_page_ids:
            st.write("Unexpected pages: " + ", ".join(audit.unexpected_page_ids))
        if not audit.common_pages_in_expected_order:
            st.write("Shared pages are not in the approved reference order.")
        if not audit.closing_page_is_last:
            st.write("The closing page is not the final page.")
        for mismatch in audit.content_mismatches:
            st.write(mismatch)


def _data_layer_version_key() -> int:
    if _data_layer.__file__ is None:
        raise RuntimeError("The data layer has no identifiable source file.")
    root = Path(_data_layer.__file__).resolve().parent
    version = file_version([
        root / name for name in (
            "data_layer.py", "auth.py", "cases_spec.py", "file_persistence.py",
            "sql_source.py", "availability_source.py", "brandd.py", "store_tiers.py", "carry_forward.py",
            "journey_plan.py",
        )
    ])
    return int(version[:16], 16)


def _default_week_selection(
    week_options: list[str], initial_weeks: list[str], initial_periods: list[str], latest_complete_week: str,
) -> list[str]:
    """Links without a week or period open on the last complete ISO week, not an all-weeks view."""
    if initial_weeks or initial_periods:
        return list(initial_weeks)
    return [latest_complete_week] if latest_complete_week in week_options else []


def _collect_missing_packshots(pages: list[dict[str, Any]]) -> list[str]:
    from export_pdf import collect_missing_sku_packshots
    return collect_missing_sku_packshots(pages=pages)


def _load_export_shared_styles_module() -> Any:
    import export_shared_styles as export_shared_styles_module
    return export_shared_styles_module


def _load_export_pdf_module() -> Any:
    import export_pdf as export_pdf_module
    return export_pdf_module


def _compute_layout_pages(
    *,
    filtered_df: pd.DataFrame,
    selected_channel: str,
    active_filters: DashboardFilters,
    reference_profile: str | None = None,
) -> list[dict[str, Any]]:
    import layout_engine as layout_engine_module

    return layout_engine_module.compute_layout(
        filtered_df,
        selected_channel=selected_channel,
        active_filters=active_filters,
        reference_profile=reference_profile,
    )


def _render_plotly_pages(filtered_df: pd.DataFrame, pages: list[dict[str, Any]]) -> None:
    _render_deck_preview_pages(filtered_df, pages)


def _build_deck_preview_html(
    *,
    pages: list[dict[str, Any]],
    generated_at: str,
    plotly_js: str | None = None,
    theme: dict[str, Any] | None = None,
    fit_to_width: bool = True,
) -> str:
    export_pdf_module = _load_export_pdf_module()
    render_theme = theme or theme_for_profile(pages[0].get("reference_profile") if pages else None)
    rendered = export_pdf_module.render_report_html(
        pages=pages,
        generated_at=generated_at,
        theme=render_theme, plotly_js=plotly_js, preview=True,
    )
    preview_overrides = f"""
    <style id="deck-preview-boundaries">
      :root {{
        --preview-scale: 1;
      }}
      body {{
        background: {render_theme["background"]};
        padding: 16px 0 22px 0;
        overflow-x: {"hidden" if fit_to_width else "auto"};
      }}
      .pdf-page {{
        position: absolute;
        inset: 0 auto auto 0;
        margin: 0;
        transform: scale(var(--preview-scale));
        transform-origin: top left;
      }}
      .preview-page-shell {{
        position: relative;
        margin: 0 auto 14px auto;
        overflow: hidden;
        box-shadow:
          0 0 0 1px {render_theme["accent_subtle"]},
          0 12px 26px {render_theme["background"]};
      }}
      .pdf-page::after {{
        content: "Export Page " attr(data-page-number);
        position: absolute;
        top: 6px;
        right: 10px;
        color: {render_theme["muted_text"]};
        font-size: 11px;
        line-height: 1.2;
        letter-spacing: 0.2px;
        padding: 2px 6px;
        border-radius: 6px;
        border: 1px solid {render_theme["accent_subtle"]};
        background: {render_theme["background"]};
      }}
    </style>
    <script id="deck-preview-responsive-fit">
      (() => {{
        const sourceWidth = 1600;
        const sourceHeight = 900;
        const horizontalPadding = 32;
        const pages = Array.from(document.querySelectorAll(".pdf-page"));

        for (const page of pages) {{
          if (page.parentElement?.classList.contains("preview-page-shell")) {{
            continue;
          }}
          const shell = document.createElement("div");
          shell.className = "preview-page-shell";
          page.parentNode.insertBefore(shell, page);
          shell.appendChild(page);
        }}

        const fitPages = () => {{
          const availableWidth = Math.max(
            1,
            document.documentElement.clientWidth - horizontalPadding
          );
          const scale = {"Math.min(1, availableWidth / sourceWidth)" if fit_to_width else "1"};
          document.documentElement.style.setProperty("--preview-scale", String(scale));
          for (const shell of document.querySelectorAll(".preview-page-shell")) {{
            shell.style.width = `${{sourceWidth * scale}}px`;
            shell.style.height = `${{sourceHeight * scale}}px`;
          }}
        }};

        fitPages();
        window.addEventListener("resize", fitPages);
      }})();
    </script>
    """
    return rendered.replace("</body>", f"{preview_overrides}</body>")


def _render_deck_preview_pages(
    filtered_df: pd.DataFrame, pages: list[dict[str, Any]], *,
    rendered_pages: list[dict[str, Any]] | None = None, theme: dict[str, Any] | None = None,
    generated_at: str | None = None, fit_to_width: bool = True,
) -> None:
    export_pdf_module = _load_export_pdf_module()
    render_theme = theme or theme_for_profile(pages[0].get("reference_profile") if pages else None)
    if rendered_pages is None:
        rendered_pages = export_pdf_module._build_pdf_pages(filtered_df=filtered_df, pages=pages, theme=render_theme)
    if not rendered_pages:
        st.warning("No pages available for deck preview.")
        return

    st.caption(
        f"Deck parity preview: {len(rendered_pages)} export pages with fixed boundaries "
        "(scroll to review full output order)."
    )
    st.caption("One shared PDF/PPT template. Charts load near the viewport; use Actual size to read fine labels.")

    preview_html = _build_deck_preview_html(
        pages=rendered_pages,
        generated_at=generated_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        theme=render_theme, fit_to_width=fit_to_width,
    )
    st.iframe(preview_html, height=1200)

    missing_entries: list[str] = []
    for rendered_page in rendered_pages:
        page_number = int(rendered_page.get("page_number", 0))
        for missing_sku in rendered_page.get("missing_packshots", []):
            entry = str(missing_sku).strip()
            if not entry:
                continue
            missing_entries.append(f"Page {page_number}: {entry}")
    if missing_entries:
        with st.expander("Missing packshots in deck preview"):
            for entry in sorted(set(missing_entries)):
                st.write(f"- {entry}")


@st.cache_data(ttl=900, max_entries=8, show_spinner=False)
def _load_tidy_dataframe_cached(
    config: PowerBIConfig,
    dashboard_filters: DashboardFilters,
    refresh_nonce: int,
    data_layer_version_key: int,
) -> tuple[pd.DataFrame, dict[str, str]]:
    del refresh_nonce
    del data_layer_version_key
    frame, sources = _data_layer.load_tidy_dataframe(config, filters=dashboard_filters)
    frame.attrs["loaded_at"] = datetime.now().isoformat(timespec="seconds")
    return frame, sources


@st.cache_data(ttl=3600, max_entries=8, show_spinner=False)
def _load_filter_options_cached(
    config: PowerBIConfig,
    selected_channel: str,
    refresh_nonce: int,
    data_layer_version_key: int,
) -> dict[str, list[str]]:
    del refresh_nonce
    del data_layer_version_key
    return _data_layer.load_filter_options(config, channels=[selected_channel])


@st.cache_data(ttl=900, max_entries=4, show_spinner=False)
def _prepare_pages_cached(
    frame: pd.DataFrame, pages: list[dict[str, Any]], theme: dict[str, Any], rendering_version_key: str
) -> tuple[list[dict[str, Any]], str]:
    del rendering_version_key
    from export_pdf import _build_pdf_pages
    return _build_pdf_pages(frame, pages, theme), datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def main() -> None:
    st.set_page_config(page_title="Client Dynamic Scorecard", layout="wide")
    new_session = "active_dashboard_filters" not in st.session_state
    st.title("Client Weekly Scorecard — Dynamic Streamlit Pipeline")
    st.caption("Data pulled via cached-auth DAX queries using query-time filter context.")
    try:
        require_current_implementation()
    except RuntimeError as error:
        st.error(str(error))
        return

    with st.sidebar.expander("Data sources and authentication", expanded=False):
        st.header("Data source")
        workspace_id = st.text_input("Workspace ID", value="00000000-0000-0000-0000-000000000000")
        # Every model id's default lives in data_layer, so scripts/check_datasets.py checks exactly what the app reads.
        default_convenience_dataset = os.getenv("PBI_CONVENIENCE_DATASET_ID", _data_layer.DEFAULT_CONVENIENCE_DATASET_ID)
        default_grocery_dataset = os.getenv("PBI_GROCERY_DATASET_ID", _data_layer.DEFAULT_GROCERY_DATASET_ID)
        default_coverage_dataset = os.getenv("PBI_COVERAGE_DATASET_ID", _data_layer.DEFAULT_COVERAGE_DATASET_ID)
        default_cases_dataset = os.getenv("PBI_CASES_DATASET_ID", _data_layer.DEFAULT_CASES_DATASET_ID)
        default_share_dataset = os.getenv("PBI_SHARE_DATASET_ID", _data_layer.DEFAULT_SHARE_DATASET_ID)
        default_cooler_dataset = os.getenv("PBI_COOLER_DATASET_ID", _data_layer.DEFAULT_COOLER_DATASET_ID)
        default_activations_dataset = os.getenv("PBI_ACTIVATIONS_DATASET_ID", _data_layer.DEFAULT_ACTIVATIONS_DATASET_ID)
        default_eposfeed_dataset = os.getenv("PBI_EPOSFEED_DATASET_ID", _data_layer.DEFAULT_EPOSFEED_DATASET_ID)
        convenience_dataset_id = st.text_input("Convenience dataset ID", value=default_convenience_dataset)
        grocery_dataset_id = st.text_input("Grocery dataset ID", value=default_grocery_dataset)
        coverage_dataset_id = st.text_input("Coverage dataset ID", value=default_coverage_dataset)
        cases_dataset_id = st.text_input("Cases dataset ID", value=default_cases_dataset)
        share_dataset_id = st.text_input("Share dataset ID", value=default_share_dataset)
        cooler_dataset_id = st.text_input("Cooler Audit dataset ID", value=default_cooler_dataset)
        activations_dataset_id = st.text_input("Activations dataset ID", value=default_activations_dataset)
        eposfeed_dataset_id = st.text_input("Eposfeed dataset ID", value=default_eposfeed_dataset)
        availability_dataset_id = st.text_input(
            "Client Availability dataset ID (Distribution from the cutover)",
            value=os.getenv("PBI_AVAILABILITY_DATASET_ID", _data_layer.DEFAULT_AVAILABILITY_DATASET_ID),
        )
        new_source_cutover_week = st.text_input(
            "New-source cutover week (blank = legacy models only)",
            value=os.getenv("CLIENT_NEW_SOURCE_CUTOVER_WEEK", _data_layer.DEFAULT_NEW_SOURCE_CUTOVER_WEEK),
        )
        brandd_dataset_id = st.text_input(
            "BRANDD off-licence report dataset ID (BRANDD store universe and last legacy checks)",
            value=os.getenv("PBI_BRANDD_DATASET_ID", _data_layer.DEFAULT_BRANDD_DATASET_ID),
        )
        st.caption(
            "Report-backed sources: ROI Distribution Convenience, ROI Distribution Grocery, "
            "Client Coverage ROI, ROI - Cases Ordered, ROI Share of Shelf, ROI Cooler Audit, "
            "Client ROI Activations PFS, Eposfeed Report. From the cutover week: Distribution from "
            "Client Availability; Share of Shelf and Cases from Field System SQL (company VPN required)."
        )
        client_id = st.text_input("Client ID", value="1950a258-227b-4e31-a9cf-717495945fc2")
        tenant_id = st.text_input("Tenant ID", value="organizations")
        verify_ssl = st.checkbox("Verify SSL certificates", value=True)

    with st.sidebar:
        distribution_week_lock_enabled = False
        clear_distribution_locks = False
        if SUPPORTS_DISTRIBUTION_WEEK_LOCK:
            distribution_week_lock_enabled = st.checkbox(
                "Freeze selected-week Distribution snapshot locally",
                value=False,
            )
            st.caption(
                "Distribution is calculated with Latest As Of logic. This optional local snapshot "
                "also freezes later source corrections/backfills for the same week and filter context."
            )
            clear_distribution_locks = st.button("Clear locked Distribution week snapshots")
        preview_scale = st.selectbox("Preview scale", ["Fit to width", "Actual size"])

        st.header("Filters")
        default_channel = st.query_params.get("channel", st.session_state.get("active_channel", "Convenience"))
        if default_channel not in ("Convenience", "Grocery"):
            st.error("The report link contains an unsupported channel.")
            return
        selected_channels = st.multiselect(
            "Channel",
            options=["Convenience", "Grocery"],
            default=[default_channel],
        )
        st.caption("Apply filter edits in one go, then use Refresh only when you need a fresh Power BI pull.")

    if len(selected_channels) != 1:
        st.error("Select exactly one channel to load data.")
        return
    selected_channel = selected_channels[0]

    if not all([workspace_id, convenience_dataset_id, coverage_dataset_id, cases_dataset_id, share_dataset_id]):
        st.error("Workspace plus Convenience/Coverage/Cases/Share dataset IDs are required.")
        return

    config_kwargs: dict[str, Any] = {
        "workspace_id": workspace_id,
        "core_dataset_id": convenience_dataset_id,
        "tenant_id": tenant_id,
        "client_id": client_id,
        "convenience_dataset_id": convenience_dataset_id,
        "grocery_dataset_id": grocery_dataset_id,
        "coverage_dataset_id": coverage_dataset_id,
        "cases_dataset_id": cases_dataset_id,
        "share_dataset_id": share_dataset_id,
        "cooler_dataset_id": cooler_dataset_id,
        "activations_dataset_id": activations_dataset_id,
        "eposfeed_dataset_id": eposfeed_dataset_id,
        "verify_ssl": verify_ssl,
        "availability_dataset_id": availability_dataset_id.strip(),
        "new_source_cutover_week": new_source_cutover_week.strip(),
        "brandd_dataset_id": brandd_dataset_id.strip() or _data_layer.DEFAULT_BRANDD_DATASET_ID,
    }
    if SUPPORTS_DISTRIBUTION_WEEK_LOCK:
        config_kwargs["distribution_week_lock_enabled"] = distribution_week_lock_enabled

    config = PowerBIConfig(
        **config_kwargs,
    )

    if clear_distribution_locks:
        removed = clear_distribution_week_locks()
        st.session_state["refresh_nonce"] = int(st.session_state.get("refresh_nonce", 0)) + 1
        st.sidebar.success(f"Cleared {removed} locked distribution-week snapshot(s).")

    if "refresh_nonce" not in st.session_state:
        st.session_state["refresh_nonce"] = 0

    with st.sidebar:
        refresh_data = st.button("Refresh from Power BI", type="primary")
        refresh_options = st.button("Refresh filter options")
    if refresh_data:
        st.session_state["refresh_nonce"] += 1
    if "options_nonce" not in st.session_state:
        st.session_state["options_nonce"] = 0
    if refresh_options:
        st.session_state["options_nonce"] += 1
        _data_layer.clear_query_metadata_cache()

    with st.sidebar:
        try:
            with st.spinner("Loading filter options..."):
                filter_options = _load_filter_options_cached(
                    config=config,
                    selected_channel=selected_channel,
                    refresh_nonce=int(st.session_state["options_nonce"]),
                    data_layer_version_key=_data_layer_version_key(),
                )
        except RuntimeError as error:
            st.error(str(error))
            return

        initial_weeks = st.query_params.get_all("week")
        initial_periods = st.query_params.get_all("period")
        if any(value not in filter_options["week"] for value in initial_weeks):
            st.error("The report link contains a week not available in this model.")
            return
        if any(value not in filter_options["period"] for value in initial_periods):
            st.error("The report link contains a period not available in this model.")
            return
        initial_weeks = _default_week_selection(
            filter_options["week"], initial_weeks, initial_periods, _data_layer.latest_complete_week_label(),
        )
        with st.form("dashboard-filter-form", clear_on_submit=False):
            rtm = st.multiselect("RTM", options=filter_options["rtm"], default=[])
            rbm = st.multiselect("RBM", options=filter_options["rbm"], default=[])
            region = st.multiselect("Region", options=filter_options["region"], default=[])
            rsm = st.multiselect("RSM", options=filter_options["rsm"], default=[])
            sm = st.multiselect("SM", options=filter_options["sm"], default=[])
            tier = st.multiselect("Tier", options=filter_options["tier"], default=[])
            section = st.multiselect("Section", options=filter_options["section"], default=[])
            product_option = st.multiselect("Products (model)", options=filter_options["products"], default=[])
            badges = st.multiselect("Badge", options=filter_options["badge"], default=[])
            store_names = st.multiselect("Store Name", options=filter_options["store_name"], default=[])
            week_value = st.multiselect("Week", options=filter_options["week"], default=initial_weeks)
            period_value = st.multiselect("Period", options=filter_options["period"], default=initial_periods)
            apply_filter_changes = st.form_submit_button("Apply filter changes")
        st.caption(
            "Tier/Section/Product filters currently apply to distribution sections. "
            "Coverage/Cases/Share cards do not have product-hierarchy grain in their source models."
        )

    normalized_weeks = _normalize_multi_selection(week_value, filter_options["week"])
    normalized_periods = _normalize_multi_selection(period_value, filter_options["period"])
    if normalized_weeks and normalized_periods:
        st.error("Choose Week or Period, not both. Each uses its own immediate predecessor.")
        return
    candidate_filters = DashboardFilters(
        channels=tuple(selected_channels),
        rtm=_normalize_multi_selection(rtm, filter_options["rtm"]),
        rbm=_normalize_multi_selection(rbm, filter_options["rbm"]),
        region=_normalize_multi_selection(region, filter_options["region"]),
        rsm=_normalize_multi_selection(rsm, filter_options["rsm"]),
        sm=_normalize_multi_selection(sm, filter_options["sm"]),
        tier=_normalize_multi_selection(tier, filter_options["tier"]),
        section=_normalize_multi_selection(section, filter_options["section"]),
        products=_normalize_multi_selection(product_option, filter_options["products"]),
        badges=_normalize_multi_selection(badges, filter_options["badge"]),
        store_names=_normalize_multi_selection(store_names, filter_options["store_name"]),
        week=normalized_weeks,
        period=normalized_periods,
    )
    channel_state_key = "active_channel"
    filters_state_key = "active_dashboard_filters"
    channel_changed = st.session_state.get(channel_state_key) != selected_channel
    if filters_state_key not in st.session_state or channel_changed:
        st.session_state[filters_state_key] = candidate_filters
        st.session_state[channel_state_key] = selected_channel
    elif apply_filter_changes:
        st.session_state[filters_state_key] = candidate_filters
    active_dashboard_filters: DashboardFilters = st.session_state[filters_state_key]

    if apply_filter_changes:
        st.sidebar.success("Filter changes applied.")

    channel_key = "grocery" if selected_channel == "Grocery" else "convenience"
    cadence = "period" if active_dashboard_filters.period else "weekly"
    available_profiles = [
        profile_id for profile_id, profile in REPORT_PROFILES.items()
        if profile.contract.channel == channel_key and profile.contract.cadence == cadence
    ]
    default_profile = {("convenience", "weekly"): "impulse-w37", ("grocery", "weekly"): "grocery-w39"}.get(
        (channel_key, cadence), available_profiles[0],
    )
    requested_profile = st.query_params.get("profile", default_profile)
    if requested_profile not in available_profiles:
        if new_session:
            st.error("The report link's reference profile does not match the selected channel and cadence.")
            return
        requested_profile = default_profile
    profile_id = st.sidebar.selectbox(
        "Reference layout", available_profiles, index=available_profiles.index(requested_profile),
        format_func=lambda value: REPORT_PROFILES[value].label,
        key=f"reference-layout-{channel_key}-{cadence}",
    )
    config = replace(config, reference_profile=profile_id)
    render_theme = theme_for_profile(profile_id)

    load_started_at = time.perf_counter()
    try:
        with st.spinner("Loading data..."):
            tidy_df, source_index = _load_tidy_dataframe_cached(
                config=config,
                dashboard_filters=active_dashboard_filters,
                refresh_nonce=int(st.session_state["refresh_nonce"]),
                data_layer_version_key=_data_layer_version_key(),
            )
    except RuntimeError as error:
        st.error(str(error))
        return
    load_duration = time.perf_counter() - load_started_at

    with st.expander("Metric source mapping"):
        for metric_name, source_name in source_index.items():
            st.write(f"- **{metric_name}**: `{source_name}`")
        space_provenance = _space_provenance_frame(tidy_df)
        if not space_provenance.empty:
            st.markdown("**Space calculation detail**")
            st.caption(
                "Summary Space uses [Facings %] = [# Client Facings] / [# Total Facings] over every Correct "
                "capture taken in the week (the dashboard's [% Share of Space] for the week)."
            )
            st.dataframe(
                space_provenance,
                hide_index=True,
                width="stretch",
            )

    tidy_df.attrs["source_configuration"] = canonical_options(config)
    tidy_df.attrs["active_filters"] = canonical_options(active_dashboard_filters)
    try:
        tidy_df.attrs["source_issues"] = source_issues(source_index)
    except ValueError as error:
        st.error(f"Invalid source diagnostics: {error}")
        return
    try:
        pages = _compute_layout_pages(
            filtered_df=tidy_df, selected_channel=selected_channel,
            active_filters=active_dashboard_filters, reference_profile=profile_id,
        )
    except (ValueError, NotImplementedError) as error:
        st.warning(str(error))
        st.info("No reference-matched export is offered for an unimplemented or incompatible profile.")
        return
    if not pages:
        st.warning("No data is available for the selected reporting context.")
        return
    render_version = rendering_version()
    prepare_started_at = time.perf_counter()
    try:
        rendered_pages, generated_at = _prepare_pages_cached(tidy_df, pages, render_theme, render_version)
    except (RuntimeError, ValueError, OSError) as error:
        st.error(f"Cannot prepare the report: {error}")
        return
    prepare_duration = time.perf_counter() - prepare_started_at
    report_issues = sorted({issue for page in rendered_pages for issue in page.get("issues", [])})
    distribution_products = (
        tidy_df[(tidy_df["chart_group"] == "distribution_brand") & tidy_df["product"].notna()]["product"].nunique()
    )
    st.caption(
        f"Rows: {len(tidy_df):,} | Distribution brands: {distribution_products} | "
        f"Metrics: {tidy_df['metric'].nunique()} | Pages: {len(pages)} | "
        f"Data/cache: {load_duration:.1f}s | Payload/cache: {prepare_duration:.1f}s"
    )
    _render_deck_contract_status(
        pages=pages,
        selected_channel=selected_channel,
        active_filters=active_dashboard_filters,
        reference_profile=profile_id,
    )
    if report_issues:
        st.warning(f"This is a draft report: {len(report_issues)} data/asset gaps need attention.")
        with st.expander("Report gaps and source diagnostics", expanded=False):
            for issue in report_issues:
                st.write(issue)

    export_context_key = report_context_key(
        config=config, filters=active_dashboard_filters, profile_id=profile_id,
        version=render_version, frame=tidy_df,
    )
    if st.session_state.get("export_context_key") != export_context_key:
        st.session_state["export_context_key"] = export_context_key
        st.session_state.pop("export_pdf_bytes", None)
        st.session_state.pop("export_pdf_name", None)
        st.session_state.pop("export_pdf_error", None)
        st.session_state.pop("export_pptx_bytes", None)
        st.session_state.pop("export_pptx_name", None)
        st.session_state.pop("export_pptx_error", None)

    with st.sidebar:
        st.header("Export")
        allow_draft = st.checkbox("Allow draft export with the listed gaps", value=False) if report_issues else True
        if st.button("Export PDF", disabled=not allow_draft):
            from export_pdf import export_filtered_view_pdf

            try:
                with st.spinner("Generating PDF export..."):
                    pdf_bytes = export_filtered_view_pdf(
                        filtered_df=tidy_df, pages=pages, theme=render_theme,
                        rendered_pages=rendered_pages, generated_at=generated_at,
                    )
                st.session_state["export_pdf_bytes"] = bytes(pdf_bytes)
                st.session_state["export_pdf_name"] = f"{'DRAFT-' if report_issues else ''}client-scorecard-{datetime.now().strftime('%Y%m%d-%H%M%S')}.pdf"
                st.session_state.pop("export_pdf_error", None)
                st.success("Draft PDF ready." if report_issues else "PDF generated; data approval is separate.")
            except Exception as error:  # noqa: BLE001
                st.session_state["export_pdf_error"] = str(error)
                st.session_state.pop("export_pdf_bytes", None)
                st.session_state.pop("export_pdf_name", None)

        if st.button("Export PowerPoint (.pptx)", disabled=not allow_draft):
            from export_pptx import export_filtered_view_pptx

            try:
                with st.spinner("Generating PowerPoint export..."):
                    pptx_bytes = export_filtered_view_pptx(
                        filtered_df=tidy_df, pages=pages, theme=render_theme,
                        rendered_pages=rendered_pages, generated_at=generated_at,
                    )
                st.session_state["export_pptx_bytes"] = bytes(pptx_bytes)
                st.session_state["export_pptx_name"] = (
                    f"{'DRAFT-' if report_issues else ''}client-scorecard-{datetime.now().strftime('%Y%m%d-%H%M%S')}.pptx"
                )
                st.session_state.pop("export_pptx_error", None)
                st.success("Draft PowerPoint ready." if report_issues else "PowerPoint generated; data approval is separate.")
            except Exception as error:  # noqa: BLE001
                st.session_state["export_pptx_error"] = str(error)
                st.session_state.pop("export_pptx_bytes", None)
                st.session_state.pop("export_pptx_name", None)

        export_pdf_error = st.session_state.get("export_pdf_error")
        if export_pdf_error:
            st.error(f"PDF export failed: {export_pdf_error}")
        export_pptx_error = st.session_state.get("export_pptx_error")
        if export_pptx_error:
            st.error(f"PowerPoint export failed: {export_pptx_error}")

        sidebar_pdf_bytes = st.session_state.get("export_pdf_bytes")
        if isinstance(sidebar_pdf_bytes, bytes):
            st.caption(f"Last PDF export size: {len(sidebar_pdf_bytes):,} bytes")
        sidebar_pptx_bytes = st.session_state.get("export_pptx_bytes")
        if isinstance(sidebar_pptx_bytes, bytes):
            st.caption(f"Last PowerPoint export size: {len(sidebar_pptx_bytes):,} bytes")

    export_pdf_error = st.session_state.get("export_pdf_error")
    if export_pdf_error:
        st.error(f"PDF export failed: {export_pdf_error}")
    export_pptx_error = st.session_state.get("export_pptx_error")
    if export_pptx_error:
        st.error(f"PowerPoint export failed: {export_pptx_error}")

    pdf_bytes = st.session_state.get("export_pdf_bytes")
    if isinstance(pdf_bytes, bytes):
        st.download_button(
            label="Download PDF",
            data=pdf_bytes,
            file_name=st.session_state.get("export_pdf_name", "client-scorecard.pdf"),
            mime="application/pdf",
            key="download-pdf-main",
            on_click="ignore",
        )
    pptx_bytes = st.session_state.get("export_pptx_bytes")
    if isinstance(pptx_bytes, bytes):
        st.download_button(
            label="Download PowerPoint (.pptx)",
            data=pptx_bytes,
            file_name=st.session_state.get("export_pptx_name", "client-scorecard.pptx"),
            mime="application/vnd.openxmlformats-officedocument.presentationml.presentation",
            key="download-pptx-main",
            on_click="ignore",
        )

    _render_deck_preview_pages(
        tidy_df, pages, rendered_pages=rendered_pages, theme=render_theme,
        generated_at=generated_at, fit_to_width=preview_scale == "Fit to width",
    )


if __name__ == "__main__":
    main()
