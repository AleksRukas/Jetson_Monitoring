"""
=============================================================================
Script Name: Jetson Orin AGX Monitoring Service
Version: 1.0.0
Description: Monitors NVIDIA Jetson Orin AGX vitals (CPU, GPU, RAM, Power,
             Temperatures) and vLLM throughput (Tokens/sec). It pushes
             metrics to InfluxDB for Grafana visualization and provides
             status updates on demand via a Telegram bot.
=============================================================================
"""

import os
import time
import yaml
import asyncio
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

# State variables for TPS calculation
last_vllm_tokens = None
last_vllm_time = None

def get_vllm_tokens():
    try:
        res = requests.get(config["llm_metrics"], timeout=5)
        prompt_tokens = 0
        gen_tokens = 0
        # Standard prometheus metric parsing
        for line in res.text.splitlines():
            if line.startswith('vllm:prompt_tokens_total'):
                prompt_tokens += float(line.split()[-1])
            elif line.startswith('vllm:generation_tokens_total'):
                gen_tokens += float(line.split()[-1])
        return prompt_tokens + gen_tokens
    except Exception as e:
        if config.get("debug"):
            print(f"Error fetching vLLM metrics: {e}")
        return None

def get_current_metrics(jetson):
    global last_vllm_tokens, last_vllm_time
    metrics = {}
    
    # 1. Jetson Vitals
    if jetson.ok():
        metrics['cpu'] = jetson.cpu
        
        # Robust GPU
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
            
        # Robust Temps
        metrics['temps'] = {}
        try:
            for name, data in jetson.temperature.items():
                try:
                    if hasattr(data, 'get') and data.get('temp') is not None:
                        metrics['temps'][name] = data.get('temp')
                    elif isinstance(data, (int, float)):
                        metrics['temps'][name] = data
                except Exception:
                    continue
        except Exception:
            pass
                
        # Robust Power
        try:
            metrics['power'] = jetson.power['tot']['power']
        except Exception:
            metrics['power'] = 0

    # 2. vLLM Tokens/Sec
    current_tokens = get_vllm_tokens()
    current_time = time.time()
    tps = 0.0
    
    if current_tokens is not None:
        if last_vllm_tokens is not None and last_vllm_time is not None:
            delta_tokens = current_tokens - last_vllm_tokens
            delta_time = current_time - last_vllm_time
            if delta_time > 0:
                tps = delta_tokens / delta_time
        last_vllm_tokens = current_tokens
        last_vllm_time = current_time
        
    metrics['tps'] = tps
    return metrics

async def influx_push_task(jetson):
    interval = config.get("poll_interval_seconds", 10)
    if not config.get("influx_db"):
        print("InfluxDB writing is disabled in config.")
        return

    client = InfluxDBClient(url=config["influx_url"], token=INFLUX_TOKEN, org=config["influx_org"])
    write_api = client.write_api(write_options=SYNCHRONOUS)
    print(f"Started InfluxDB push task (interval: {interval}s)")
    
    while True:
        try:
            metrics = get_current_metrics(jetson)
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
    metrics = get_current_metrics(jetson)
    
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
    cpu_temp = temps.get('CPU', temps.get('cpu', 'N/A'))
    gpu_temp = temps.get('GPU', temps.get('gpu', 'N/A'))
    ssd_temp = temps.get('NVMe', temps.get('nvme', 'N/A'))
    
    msg = (
        f"🤖 *Jetson Orin AGX Status*\n\n"
        f"⚡ *vLLM TPS*: `{metrics.get('tps', 0):.2f} tokens/s`\n"
        f"🖥️ *CPU Avg Load*: `{cpu_avg:.1f}%`\n"
        f"🎮 *GPU Load*: `{metrics.get('gpu', 0)}%`\n"
        f"🔋 *Power*: `{metrics.get('power', 0) / 1000:.2f} W`\n"
        f"🌡️ *Temperatures*:\n"
        f"  • CPU: `{cpu_temp}°C`\n"
        f"  • GPU: `{gpu_temp}°C`\n"
        f"  • SSD: `{ssd_temp}°C`\n"
    )
    await update.message.reply_text(msg, parse_mode='Markdown')

async def main():
    print("Starting Jetson Monitoring Service...")
    jetson = jtop()
    jetson.start()
    
    app = Application.builder().token(TELEGRAM_BOT_TOKEN).build()
    app.bot_data['jetson'] = jetson
    app.add_handler(CommandHandler("status", status_command))
    app.add_handler(CommandHandler("vitals", status_command))

    asyncio.create_task(influx_push_task(jetson))
    
    print("Starting Telegram polling...")
    await app.initialize()
    await app.start()
    await app.updater.start_polling()
    
    try:
        while True:
            await asyncio.sleep(3600)
    except asyncio.CancelledError:
        pass
    finally:
        await app.updater.stop()
        await app.stop()
        await app.shutdown()
        jetson.close()

if __name__ == "__main__":
    asyncio.run(main())