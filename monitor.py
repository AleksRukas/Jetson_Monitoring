"""
=============================================================================
Script Name: Jetson Orin AGX Monitoring Service
Version: 1.3.0
Description: Monitors NVIDIA Jetson Orin AGX vitals (CPU, GPU, RAM, Power,
             Temperatures including NVMe SSD) and LLM decode throughput
             (generation Tokens/sec) for vLLM and llama.cpp. It pushes metrics
             to InfluxDB for Grafana visualization and provides on-demand
             status updates via a Telegram bot.
=============================================================================
"""

import os
import time
import yaml
import re
import asyncio
import subprocess
import json
import requests
from dotenv import load_dotenv
from jtop import jtop
from influxdb_client import InfluxDBClient, Point
from influxdb_client.client.write_api import SYNCHRONOUS
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

# Load Env
load_dotenv()
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
INFLUX_TOKEN = os.getenv("INFLUX_TOKEN")

# Load Config
with open("config.yaml", "r") as f:
    config = yaml.safe_load(f)

def get_nvme_temp(dev):
    """
    Reads the temperature from an NVMe drive using nvme-cli.
    Returns temperature in Celsius or None if failed.
    This function is self-contained to avoid module import issues in Docker.
    """
    try:
        # Run the command with sudo. Ensure 'nvme-cli' is installed in the container
        # and the docker user has passwordless sudo rights for this command.
        result = subprocess.run(
            ['sudo', 'nvme', 'smart-log', dev, '-o', 'json'],
            capture_output=True,
            text=True,
            timeout=10
        )
        
        if result.returncode != 0:
            return None

        data = json.loads(result.stdout)
        t = data.get('temperature')
        if t is None:
            return None

        # nvme-cli returns Kelvin if value > 200, else Celsius
        temp_c = t - 273.15 if t > 200 else float(t)
        return temp_c

    except json.JSONDecodeError as e:
        if config.get("debug"):
            print(f"DEBUG: Failed to parse nvme-cli JSON: {e}")
        return None
    except subprocess.TimeoutExpired:
        return None
    except Exception as e:
        if config.get("debug"):
            print(f"DEBUG: Unexpected error in get_nvme_temp: {e}")
        return None

class TpsCalculator:
    """A helper class to encapsulate TPS calculation state."""
    def __init__(self):
        self._last_tokens = None
        self._last_seconds = None
        self._last_time = None
        self._last_backend = None
        num_pat = r"([0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)"
        # vLLM counter (uses wall-clock dt)
        self._vllm_gen_re = re.compile(
            rf"^vllm:generation_tokens_total(?:\{{[^}}]*\}})?\s+{num_pat}"
        )
        # llama.cpp counters (uses exact GPU decode seconds for benchmark-accurate TPS, including MTP)
        self._llama_gen_re = re.compile(
            rf"^llamacpp:tokens_predicted_total(?:\{{[^}}]*\}})?\s+{num_pat}"
        )
        self._llama_sec_re = re.compile(
            rf"^llamacpp:tokens_predicted_seconds_total(?:\{{[^}}]*\}})?\s+{num_pat}"
        )

    def _get_metrics(self):
        try:
            res = requests.get(config["llm_metrics"], timeout=5)
            res.raise_for_status()
            vllm_tokens = 0.0
            vllm_found = False
            llama_tokens = None
            llama_seconds = None
            for line in res.text.splitlines():
                m = self._vllm_gen_re.match(line)
                if m:
                    vllm_tokens += float(m.group(1))
                    vllm_found = True
                    continue
                m = self._llama_gen_re.match(line)
                if m:
                    llama_tokens = float(m.group(1))
                    continue
                m = self._llama_sec_re.match(line)
                if m:
                    llama_seconds = float(m.group(1))
            if llama_tokens is not None and llama_seconds is not None:
                if config.get("debug"):
                    print(f"DEBUG: llama.cpp tokens={llama_tokens}, seconds={llama_seconds}")
                return ("llamacpp", llama_tokens, llama_seconds)
            if vllm_found:
                if config.get("debug"):
                    print(f"DEBUG: vLLM generation tokens: {vllm_tokens}")
                return ("vllm", vllm_tokens, None)
            if config.get("debug"):
                print(f"DEBUG: LLM metrics returned but no matching lines. URL: {config['llm_metrics']}")
                print(f"DEBUG: First 500 chars of response:\n{res.text[:500]}")
            return None
        except requests.RequestException as e:
            if config.get("debug"):
                print(f"Error fetching LLM metrics: {e}")
            return None

    def calculate(self):
        sample = self._get_metrics()
        current_time = time.time()
        tps = 0.0
        if sample is not None:
            backend, current_tokens, current_seconds = sample
            if self._last_backend == backend and self._last_tokens is not None:
                delta_tokens = current_tokens - self._last_tokens
                if backend == "llamacpp" and self._last_seconds is not None:
                    delta_sec = current_seconds - self._last_seconds
                    if delta_tokens > 0 and delta_sec > 0:
                        tps = delta_tokens / delta_sec
                elif backend == "vllm" and self._last_time is not None:
                    dt = current_time - self._last_time
                    if delta_tokens > 0 and dt > 0:
                        tps = delta_tokens / dt
            self._last_backend = backend
            self._last_tokens = current_tokens
            self._last_seconds = current_seconds
            self._last_time = current_time
        else:
            self._last_backend = None
            self._last_tokens = None
            self._last_seconds = None
            self._last_time = current_time
        return tps if tps > 0 else 0.0

async def get_current_metrics(jetson, tps_calculator):
    metrics = {'temps': {}}
    loop = asyncio.get_running_loop()
    
    # 1. Jetson Vitals (jtop is sync)
    if jetson.ok():
        metrics['cpu'] = jetson.cpu
        
        # Robust GPU Load
        try:
            if hasattr(jetson, 'stats') and 'GPU' in jetson.stats:
                metrics['gpu'] = jetson.stats['GPU']
            elif hasattr(jetson.gpu, 'get'):
                metrics['gpu'] = jetson.gpu.get('val', 0)
            elif isinstance(jetson.gpu, (int, float)):
                metrics['gpu'] = jetson.gpu
            else:
                metrics['gpu'] = 0
        except Exception:
            metrics['gpu'] = 0
            
        # Robust RAM
        try:
            metrics['ram'] = jetson.memory['RAM']['used'] / 1024 / 1024 # MB
        except Exception:
            metrics['ram'] = 0
            
        # Robust Temps (from jtop)
        try:
            for name, data in jetson.temperature.items():
                try:
                    temp = None
                    if hasattr(data, 'get') and data.get('temp') is not None:
                        temp = data.get('temp')
                    elif isinstance(data, (int, float)):
                        temp = data
                    
                    # SANITY CHECK: Filter out invalid temps (like -256)
                    # Valid Jetson temps are typically 0-85°C. 
                    # We allow up to 150°C to catch high loads but filter hardware errors.
                    if temp is not None and 0 <= temp <= 150:
                        metrics['temps'][name] = temp
                    else:
                        if config.get("debug"):
                            print(f"Skipping invalid temp for {name}: {temp}°C")
                except Exception:
                    continue
        except Exception:
            pass
                
        # Robust Power
        try:
            metrics['power'] = jetson.power['tot']['power']
        except Exception:
            metrics['power'] = 0

    # 2. NVMe Temps (Async)
    try:
        nvme_device = '/dev/nvme0'
        if os.path.exists(nvme_device):
            # Run the synchronous get_nvme_temp in an executor
            nvme_temp = await loop.run_in_executor(None, get_nvme_temp, nvme_device)
            if nvme_temp is not None:
                metrics['temps']['nvme0'] = round(nvme_temp, 1)
                if config.get("debug"):
                    print(f"DEBUG: NVMe temp for {nvme_device}: {nvme_temp}°C")
    except Exception as e:
        if config.get("debug"):
            print(f"DEBUG: Exception fetching NVMe temps: {e}")

    # 3. LLM Tokens/Sec (vLLM / llama.cpp)
    metrics['tps'] = await loop.run_in_executor(None, tps_calculator.calculate)
    return metrics

async def influx_push_task(jetson, tps_calculator):
    interval = config.get("poll_interval_seconds", 10)
    if not config.get("influx_db"):
        print("InfluxDB writing is disabled in config.")
        return

    client = InfluxDBClient(url=config["influx_url"], token=INFLUX_TOKEN, org=config["influx_org"])
    write_api = client.write_api(write_options=SYNCHRONOUS)
    print(f"Started InfluxDB push task (interval: {interval}s)")
    
    while True:
        try:
            metrics = await get_current_metrics(jetson, tps_calculator)
            if not metrics:
                await asyncio.sleep(interval)
                continue

            p = Point("jetson_agx_vitals")
            p.field("tokens_per_sec", float(metrics.get('tps', 0)))
            p.field("gpu_load", float(metrics.get('gpu', 0)))
            p.field("power_mw", float(metrics.get('power', 0)))
            p.field("ram_used_mb", float(metrics.get('ram', 0)))
            
            if 'cpu' in metrics:
                try:
                    for name, stats in metrics['cpu'].items():
                        try:
                            util = stats['user'] + stats['nice'] + stats['system']
                            p.field(f"cpu_{name}_util", float(util))
                        except Exception:
                            continue
                except Exception:
                    pass
            
            if 'temps' in metrics:
                for name, temp in metrics['temps'].items():
                    p.field(f"temp_{name.lower()}", float(temp))

            write_api.write(bucket=config["influx_bucket"], record=p)
        except Exception as e:
            print(f"Error writing to InfluxDB: {e}")
            
        await asyncio.sleep(interval)

async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = str(update.effective_chat.id)
    if chat_id != str(TELEGRAM_CHAT_ID):
        return

    jetson = context.bot_data.get('jetson')
    tps_calculator = context.bot_data.get('tps_calculator')
    metrics = await get_current_metrics(jetson, tps_calculator)
    
    if not metrics:
        await update.message.reply_text("Metrics are currently unavailable.")
        return

    cpu_avg = 0
    try:
        cpu_total = metrics['cpu']['total']
        cpu_avg = cpu_total['user'] + cpu_total['nice'] + cpu_total['system']
    except Exception:
        pass
    
    temps = metrics.get('temps', {})
    
    # Use lowercase keys to match jtop output
    cpu_temp = temps.get('cpu', '–')
    
    # Use 'tj' (Thermal Junction) as the primary Core/GPU temp because 
    # 'gpu' temp is often -256 when idle on Orin AGX. 
    # 'tj' represents the actual silicon temperature of the CPU/GPU complex.
    gpu_temp = temps.get('tj', temps.get('gpu', '–'))
    
    soc_temp = temps.get('soc0', '–')
    ssd_temp = temps.get('nvme0', '–')

    msg = (
        f"🤖 *Jetson Orin AGX Status*\n\n"
        f"⚡ *LLM TPS*: `{metrics.get('tps', 0):.2f} tokens/s`\n"
        f"🖥️ *CPU Avg Load*: `{cpu_avg:.1f}%`\n"
        f"🎮 *GPU Load*: `{metrics.get('gpu', 0)}%`\n"
        f"🔋 *Power*: `{metrics.get('power', 0) / 1000:.2f} W`\n"
        f"🌡️ *Temperatures*:\n"
        f"  • CPU: `{cpu_temp}°C`\n"
        f"  • Core (Tj): `{gpu_temp}°C`\n"  # Renamed from GPU to Core (Tj) for accuracy
        f"  • SoC: `{soc_temp}°C`\n"
        f"  • SSD: `{ssd_temp}°C`\n"
    )
    await update.message.reply_text(msg, parse_mode='Markdown')

async def main():
    print("Starting Jetson Monitoring Service...")
    jetson = jtop()
    jetson.start()
    
    influx_tps_calculator = TpsCalculator()
    bot_tps_calculator = TpsCalculator()
    
    app = Application.builder().token(TELEGRAM_BOT_TOKEN).build()
    app.bot_data['jetson'] = jetson
    app.bot_data['tps_calculator'] = bot_tps_calculator
    app.add_handler(CommandHandler("status", status_command))
    app.add_handler(CommandHandler("vitals", status_command))

    influx_task = asyncio.create_task(influx_push_task(jetson, influx_tps_calculator))
    
    print("Starting Telegram bot polling...")
    await app.initialize()
    await app.start()
    await app.updater.start_polling()
    
    try:
        while True:
            await asyncio.sleep(3600)
    except asyncio.CancelledError:
        influx_task.cancel()
        pass
    finally:
        await app.updater.stop()
        await app.stop()
        await app.shutdown()
        jetson.close()

if __name__ == "__main__":
    asyncio.run(main())