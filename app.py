import os
import time
import streamlit as st
import requests
import pandas as pd
import plotly.express as px

ES_HOST = os.environ.get("ES_URL")
ES_INDEX = "logstash-all"
BATCH_SIZE = 1000
CACHE_FILE = os.path.join(os.path.dirname(__file__), "logs_cache.parquet")
REFRESH_INTERVAL = 30

COUNTRY_FIELD = "country"
SIZE_FIELD = "DownstreamContentSize"
TIME_FIELD = "@timestamp"

_SOURCE_FIELDS = [
    TIME_FIELD, COUNTRY_FIELD, SIZE_FIELD,
    "ClientHost", "RequestMethod", "RequestPath", "RequestHost",
    "ClientAddr", "latitude", "longitude", "RouterName", "DownstreamStatus",
]


def load_cache() -> pd.DataFrame:
    if os.path.exists(CACHE_FILE):
        return pd.read_parquet(CACHE_FILE)
    return pd.DataFrame()


def save_cache(df: pd.DataFrame):
    df.to_parquet(CACHE_FILE, index=False)


def fetch_logs(host: str, index: str, batch_size: int, since: pd.Timestamp | None) -> pd.DataFrame:
    url = f"{host.rstrip('/')}/{index}/_search"

    must_clauses = [
        {"exists": {"field": COUNTRY_FIELD}},
        {"exists": {"field": SIZE_FIELD}},
    ]
    if since is not None:
        must_clauses.append({"range": {TIME_FIELD: {"gt": since.isoformat()}}})

    payload = {
        "size": batch_size,
        "sort": [{TIME_FIELD: {"order": "asc"}}],
        "_source": _SOURCE_FIELDS,
        "query": {"bool": {"must": must_clauses}},
    }

    try:
        r = requests.post(url, json=payload, headers={"Content-Type": "application/json"}, timeout=15)
        r.raise_for_status()
        hits = r.json().get("hits", {}).get("hits", [])

        rows = []
        for hit in hits:
            src = hit["_source"]
            country = src
            for key in COUNTRY_FIELD.split("."):
                country = country.get(key, "Unknown") if isinstance(country, dict) else country
            rows.append({
                "Timestamp": src.get(TIME_FIELD),
                "Country": country,
                "Size (Bytes)": float(src.get(SIZE_FIELD, 0)),
                "Method": src.get("RequestMethod", "UNKNOWN"),
                "Path": src.get("RequestPath", "/"),
                "Host": src.get("RequestHost", ""),
                "RouterName": src.get("RouterName", ""),
                "IP": src.get("ClientAddr", ""),
                "lat": src.get("latitude", ""),
                "long": src.get("longitude", ""),
                "status": src.get("DownstreamStatus", ""),
            })

        df = pd.DataFrame(rows)
        if not df.empty:
            df["Timestamp"] = pd.to_datetime(df["Timestamp"], utc=True)
        return df

    except requests.exceptions.RequestException as e:
        st.error(f"HTTP request failed: {e}")
        return pd.DataFrame()
    except Exception as e:
        st.error(f"Error parsing response: {e}")
        return pd.DataFrame()


# --- Load cache + fetch incremental data ---
cached_df = load_cache()
since = cached_df["Timestamp"].max() if not cached_df.empty else None

fetch_status = st.empty()
with st.spinner("Fetching new logs from Elasticsearch…"):
    new_df = fetch_logs(ES_HOST, ES_INDEX, BATCH_SIZE, since)

if not new_df.empty:
    df = pd.concat([cached_df, new_df], ignore_index=True) if not cached_df.empty else new_df
    save_cache(df)
    fetch_status.success(f"Fetched **{len(new_df)}** new logs — total cached: **{len(df)}**")
elif not cached_df.empty:
    df = cached_df
    fetch_status.info(f"No new logs since {since}. Showing **{len(df)}** cached records.")
else:
    df = pd.DataFrame()
    fetch_status.warning("No data found. Check your index pattern and field names.")

# --- Dashboard ---
if not df.empty:
    df["Timestamp"] = df["Timestamp"].dt.tz_convert("Europe/Paris")

    # --- Sidebar filters (populated from cached data) ---
    st.sidebar.header("Filters")

    tz = df["Timestamp"].dt.tz
    date_min = df["Timestamp"].min().date()
    date_max = df["Timestamp"].max().date()
    sel_dates = st.sidebar.date_input(
        "Date range",
        value=(date_min, date_max),
        min_value=date_min,
        max_value=date_max,
    )
    # date_input returns a single date while the user is picking the second bound
    if isinstance(sel_dates, (list, tuple)) and len(sel_dates) == 2:
        start_dt = pd.Timestamp(sel_dates[0], tz=tz)
        end_dt = pd.Timestamp(sel_dates[1], tz=tz) + pd.Timedelta("1D") - pd.Timedelta("1s")
    else:
        start_dt = pd.Timestamp(sel_dates[0], tz=tz)
        end_dt = start_dt + pd.Timedelta("1D") - pd.Timedelta("1s")

    all_statuses = sorted(df["status"].astype(str).unique().tolist())
    sel_statuses = st.sidebar.multiselect("Status code", all_statuses, default=all_statuses)

    all_countries = sorted(df["Country"].dropna().unique().tolist())
    sel_countries = st.sidebar.multiselect("Country", all_countries, default=all_countries)

    all_routers = sorted(df["RouterName"].dropna().unique().tolist())
    sel_routers = st.sidebar.multiselect("Router name", all_routers, default=all_routers)

    mask = (
        df["Timestamp"].between(start_dt, end_dt)
        & df["status"].astype(str).isin(sel_statuses)
        & df["Country"].isin(sel_countries)
        & df["RouterName"].isin(sel_routers)
    )
    df = df[mask]

    col1, col2, col3 = st.columns(3)
    col1.metric("Total Requests", len(df))
    col2.metric("Total Data Transferred", f"{df['Size (Bytes)'].sum() / (1024 * 1024):.2f} MB")
    col3.metric("Unique Countries", df["Country"].nunique())

    st.markdown("---")

    time_range = df["Timestamp"].max() - df["Timestamp"].min()
    if time_range <= pd.Timedelta("10min"):
        freq, freq_label = "10s", "10 seconds"
    elif time_range <= pd.Timedelta("6h"):
        freq, freq_label = "1min", "minute"
    elif time_range <= pd.Timedelta("7D"):
        freq, freq_label = "1h", "hour"
    else:
        freq, freq_label = "1D", "day"

    st.subheader(f"⏱️ Requests per {freq_label} by Status Code")
    df_rpm = (
        df.set_index("Timestamp")
        .groupby([pd.Grouper(freq=freq), "status"])
        .size()
        .reset_index(name="Request Count")
    )
    df_rpm["status"] = df_rpm["status"].astype(str)
    fig_rpm = px.bar(
        df_rpm, x="Timestamp", y="Request Count", color="status", barmode="stack",
        title=f"Requests per {freq_label} (stacked by Status Code)",
    )
    st.plotly_chart(fig_rpm, use_container_width=True)

    st.markdown("---")

    st.subheader("📈 Transfer Size Over Time")
    df_sorted = df.sort_values("Timestamp")
    fig_time = px.scatter(
        df_sorted, x="Timestamp", y="RouterName", size="Size (Bytes)", color="Country",
        hover_data=["Method", "status", "Path", "Host", "IP", "lat", "long"],
        title="Request Size over Time (Colored by Country)",
    )
    st.plotly_chart(fig_time, use_container_width=True)


    st.subheader("📦 Request Size Distribution")
    fig_size = px.violin(
        df, y="Size (Bytes)", x="RouterName", color="Country",
        title="Distribution of Request Sizes (Bytes)",
    )
    st.plotly_chart(fig_size, use_container_width=True)

    st.markdown("---")

    st.subheader("🌍 Requests by Country")
    country_counts = df.groupby(["Country", "status"])["Size (Bytes)"].sum().reset_index()
    fig_country = px.scatter(
        country_counts, x="Country", y="status", size="Size (Bytes)",
        title="Top Countries by Request Volume", color_continuous_scale="Viridis",
    )
    st.plotly_chart(fig_country, use_container_width=True)

    fig_geo = px.scatter_geo(df, lat="lat", lon="long", hover_name="Country")
    st.plotly_chart(fig_geo, use_container_width=True)

    with st.expander("View Raw Data"):
        st.dataframe(df)

# --- Auto-refresh countdown ---
countdown = st.empty()
for remaining in range(REFRESH_INTERVAL, 0, -1):
    countdown.caption(f"Next refresh in {remaining}s")
    time.sleep(1)
countdown.empty()
st.rerun()
