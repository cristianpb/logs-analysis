import os
import streamlit as st
import requests
#from requests.auth import HTTPBasicAuth
import pandas as pd
import plotly.express as px

# --- Sidebar configuration for Elasticsearch ---
st.sidebar.header("Elasticsearch Connection")
es_host = os.environ.get("ES_URL")
es_user = None
es_pass = None
es_index = "logstash-all"
num_docs = st.sidebar.slider("Number of logs to fetch", 100, 10000, 1000)

# The fields to extract. Adjust these based on your specific Traefik mapping!
COUNTRY_FIELD = "country"
SIZE_FIELD = "DownstreamContentSize"
TIME_FIELD = "@timestamp"

@st.cache_data(ttl=60)
def fetch_traefik_logs(host, user, password, index, size, country_field, size_field, time_field):
    # Construct the REST API endpoint URL
    url = f"{host.rstrip('/')}/{index}/_search"
    
    # Elasticsearch JSON query payload
    query_payload = {
        "size": size,
        "sort": [{time_field: {"order": "desc"}}],
        "_source": [
            time_field,
            country_field,
            size_field,
            "ClientHost",
            "RequestMethod",
            "RequestPath",
            "RequestHost",
            "ClientAddr",
            "latitude",
            "longitude",
            "RouterName",
            "DownstreamStatus"
        ],
        "query": {
            "bool": {
                "must": [
                    {"exists": {"field": country_field}},
                    {"exists": {"field": size_field}},
                ]
            }
        },
    }

    headers = {"Content-Type": "application/json"}
    #auth = HTTPBasicAuth(user, password) if user and password else None

    try:
        # Make the POST request to the Elasticsearch REST API
        # Note: Set verify=False if you are using self-signed SSL certificates (https)
        response = requests.post(
            url, 
            json=query_payload, 
            headers=headers, 
            #auth=auth, 
            timeout=15
        )
        
        # Raise an exception for HTTP errors (401 Unauthorized, 404 Not Found, etc.)
        response.raise_for_status()
        
        # Parse the JSON response
        es_data = response.json()
        hits = es_data.get('hits', {}).get('hits', [])
        
        # Flatten the nested JSON structure into a Pandas DataFrame
        data = []
        for hit in hits:
            source = hit['_source']
            
            # Handle potentially nested geoip fields gracefully
            country = source
            for key in country_field.split('.'):
                if isinstance(country, dict):
                    country = country.get(key, "Unknown")
            
            data.append({
                "Timestamp": source.get(time_field),
                "Country": country,
                "Size (Bytes)": float(source.get(size_field, 0)),
                "Method": source.get("RequestMethod", "UNKNOWN"),
                "Path": source.get("RequestPath", "/"),
                "Host": source.get("RequestHost", ""),
                "RouterName": source.get("RouterName", ""),
                "IP": source.get("ClientAddr", ""),
                "lat": source.get("latitude", ""),
                "long": source.get("longitude", ""),
                "status": source.get("DownstreamStatus", "")
            })
            
        df = pd.DataFrame(data)
        if not df.empty:
            df['Timestamp'] = pd.to_datetime(df['Timestamp'])
            
        return df
    
    except requests.exceptions.RequestException as e:
        st.error(f"HTTP Request failed: {e}")
        return pd.DataFrame()
    except Exception as e:
        st.error(f"Error parsing data: {e}")
        return pd.DataFrame()

# --- Main Dashboard Logic ---
# Automatically fetch data when the application starts
with st.spinner("Loading data on start..."):
    df = fetch_traefik_logs(es_host, es_user, es_pass, es_index, num_docs,
        COUNTRY_FIELD, SIZE_FIELD, TIME_FIELD
    )

    if not df.empty:
        st.success(f"Successfully loaded {len(df)} logs!")
        
        # --- Top KPIs ---
        col1, col2, col3 = st.columns(3)
        col1.metric("Total Requests Displayed", len(df))
        col2.metric("Total Data Transferred", f"{df['Size (Bytes)'].sum() / (1024*1024):.2f} MB")
        col3.metric("Unique Countries", df['Country'].nunique())
        
        st.markdown("---")

        # --- Interactive Plots ---
        #plot_col1, plot_col2 = st.columns(2)

        #with plot_col1:
        st.subheader("🌍 Requests by Country")
        country_counts = df.groupby(['Country', 'status']).agg({'Size (Bytes)': sum}).reset_index()
        #country_counts.columns = ['Country', 'Request Count']
        
        fig_country = px.scatter(
            country_counts,
            x='Country', 
            y='status',
            size="Size (Bytes)",
            #color='Request Count',
            title="Top 15 Countries by Request Volume",
            color_continuous_scale="Viridis"
        )
        st.plotly_chart(fig_country, use_container_width=True)

        geo_map = px.scatter_geo(df,
                            lat='lat',
                            lon='long',
                            hover_name="Country"
                                 )

        st.plotly_chart(geo_map, use_container_width=True)

        #with plot_col2:
        st.subheader("📦 Request Size Distribution")
        fig_size = px.violin(
            df, 
            y='Size (Bytes)', 
            x='RouterName', 
            color='Country', 
            #nbins=50,
            title="Distribution of Request Sizes (Bytes)",
            #color_discrete_sequence=['#ff7f0e']
        )
        st.plotly_chart(fig_size, use_container_width=True)

        st.markdown("---")

        # --- Requests per Minute by Status Code ---
        st.subheader("⏱️ Requests per Minute by Status Code")
        df_rpm = (
            df.set_index("Timestamp")
            .groupby([pd.Grouper(freq="1min"), "status"])
            .size()
            .reset_index(name="Request Count")
        )
        df_rpm["status"] = df_rpm["status"].astype(str)
        fig_rpm = px.bar(
            df_rpm,
            x="Timestamp",
            y="Request Count",
            color="status",
            barmode="stack",
            title="Requests per Minute (stacked by Status Code)",
        )
        st.plotly_chart(fig_rpm, use_container_width=True)

        st.markdown("---")

        # --- Time Series & Data Table ---
        st.subheader("📈 Transfer Size Over Time")
        df_sorted = (
                df
                #.groupby(pd.Grouper(key="Timestamp", freq="m"))
                #.size()kk
                .sort_values("Timestamp")
        )
        fig_time = px.scatter(
            df_sorted, 
            x='Timestamp', 
            y='RouterName', 
            size='Size (Bytes)', 
            color='Country',
            hover_data=['Method', 'Path', "Host", "IP", "lat", "long"],
            title="Request Size over Time (Colored by Country)"
        )
        st.plotly_chart(fig_time, use_container_width=True)

        with st.expander("View Raw Data"):
            st.dataframe(df)

    else:
        st.warning("No data found. Ensure your index pattern, field names, and authentication are correct.")
