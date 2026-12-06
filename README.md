# 🚀 Jetson Orin AGX Monitoring Service

A lightweight, container-ready Python monitoring service designed specifically for the NVIDIA Jetson Orin AGX. This tool monitors system hardware vitals alongside **vLLM** and **`llama.cpp` (`llama-server`)** performance metrics, pushing data to InfluxDB for Grafana visualization and serving real-time updates via a Telegram Bot.

## ✨ Features

- **🖥️ Hardware Monitoring**: Tracks CPU/GPU utilization, memory usage, power consumption (Watts), and thermal data across multiple zones (CPU, GPU, NVMe).
- **⚡ LLM Metrics**: Fetches and calculates generation tokens-per-second (TPS) throughput directly from your **vLLM** (`vllm:generation_tokens_total`) or **`llama.cpp` (`llamacpp:tokens_predicted_total` / `llamacpp:tokens_predicted_seconds_total`)** Prometheus `/metrics` endpoint.
- **📊 InfluxDB & Grafana**: Continuously streams time-series data to InfluxDB, paired with a pre-configured Grafana dashboard template for gorgeous, real-time visual dashboards.
- **🤖 Telegram Bot Integration**: Offers on-demand vitals and status reports via Telegram commands (`/status` or `/vitals`).

## ⚙️ Prerequisites

- Python 3.10+
- NVIDIA Jetson board with `jetson-stats` (jtop) installed.
- InfluxDB (v2.x) instance.
- Telegram Bot Token and Chat ID.

## 🛠️ Installation & Setup

### 1. Clone the Repository
```bash
git clone https://github.com/AleksRukas/Jetson_Monitoring.git
cd Jetson_Monitoring
```

### 2. Configure Environment Variables
Create a `.env` file in the root directory and add your sensitive credentials:
```ini
TELEGRAM_BOT_TOKEN="your_telegram_bot_token"
TELEGRAM_CHAT_ID="your_telegram_chat_id"
INFLUX_TOKEN="your_influxdb_api_token"
```

### 3. Configure the Application
Edit `config.yaml` to match your local setup:
```yaml
timezone: "Asia/Kuala_Lumpur"
debug: false
llm_metrics: "http://localhost:9000/metrics" # Your vLLM or llama.cpp (/metrics) endpoint

# --- INFLUXDB ---
influx_db: true
influx_url: "http://your-influxdb-url:8086"
influx_org: "your-org"
influx_bucket: "your-bucket"
poll_interval_seconds: 10
```

> **Note for `llama.cpp` (`llama-server`) users:** Start `llama-server` with the `--metrics` flag so the Prometheus `/metrics` endpoint is enabled. No InfluxDB or Grafana schema changes are needed — both backends write to the same `tokens_per_sec` field.

## ▶️ Usage

### Running locally (Bare Metal)
Install the dependencies and run the script:
```bash
pip install -r requirements.txt
python3 monitor.py
```

### Running with Docker
Because the script relies on `jtop` to read Jetson hardware stats, you must mount the `jtop` socket when running the container.

```bash
# Build the image
docker build -t jetson-monitor .

# Run the container
docker run -d \
  --name jetson_monitor \
  --restart unless-stopped \
  -v /run/jtop.sock:/run/jtop.sock \
  -v $(pwd)/config.yaml:/app/config.yaml \
  -v $(pwd)/.env:/app/.env \
  jetson-monitor
```

## 📈 Grafana Dashboard

![Jetson Hardware Monitor Dashboard](Dashboard.JPG)

Included in this repository is `jetson-dashboard.json`. To use it:
1. Open Grafana and navigate to **Dashboards** > **Import**.
2. Upload the `jetson-dashboard.json` file.
3. Select your InfluxDB data source.
4. Enjoy your new monitoring interface!

## 💬 Telegram Commands

Once the bot is running, message it in your designated Telegram chat:
- `/status` or `/vitals` - Returns a snapshot of current system metrics including TPS, CPU/GPU load, temperatures, and power usage.