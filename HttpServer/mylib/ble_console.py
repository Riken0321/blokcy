import asyncio
from datetime import datetime


async def write_gatt_with_console(client, characteristic, data, *, target, **options):
    timestamp = datetime.now().isoformat(sep=" ", timespec="milliseconds")
    payload = bytes(data).hex(" ").upper()
    message = f"{timestamp} [BLE TX] {target} {characteristic} {len(data)}B {payload}"
    try:
        result = await client.write_gatt_char(characteristic, data, **options)
    except asyncio.CancelledError:
        print(f"{message} | 写入取消", flush=True)
        raise
    except Exception as exc:
        print(f"{message} | 写入失败: {exc}", flush=True)
        raise
    print(f"{message} | 写入完成", flush=True)
    return result
