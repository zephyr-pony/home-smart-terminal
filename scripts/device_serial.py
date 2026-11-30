"""读设备串口（ESP32 的 USB Serial/JTAG），远程调家里设备用。

设备插在服务器上时就是 `/dev/ttyACM0`（要 dialout 或 sudo），插在 Windows 上是
`COM3` 之类。这个脚本只读不写，按行打印并可按关键字过滤——真机上的状态机、
`<< 字幕`、`>> 识别` 都在这里。

用法：

    # 服务器上（xiaoma 用户要先在 dialout 组里）
    python3 scripts/device_serial.py --port /dev/ttyACM0 --seconds 30
    # 没有权限时用 sudo（会先读密码，密码别写进命令行历史）
    echo '<口令>' | sudo -S python3 scripts/device_serial.py --port /dev/ttyACM0

    # Windows
    python scripts/device_serial.py --port COM3 --seconds 20 --grep 唤醒,State

    # 只看关键行（默认过滤掉 SystemInfo 心跳）
    python3 scripts/device_serial.py --grep 'Application:,StateMachine,Wake'
"""
import argparse
import sys
import time


def main(argv=None):
    parser = argparse.ArgumentParser(description="读 ESP32 设备串口（只读）")
    parser.add_argument("--port", default="/dev/ttyACM0", help="串口名，如 /dev/ttyACM0、COM3")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--seconds", type=float, default=20, help="读多久，0 = 一直读")
    parser.add_argument("--grep", default="",
                        help="逗号分隔的关键字，命中任一才打印（默认丢掉心跳噪音）")
    parser.add_argument("--raw", action="store_true", help="打印全部，不过滤心跳")
    args = parser.parse_args(argv)

    try:
        import serial
    except ImportError:
        print("缺 pyserial：pip install pyserial", file=sys.stderr)
        return 2

    try:
        port = serial.Serial(args.port, args.baud, timeout=0.5)
    except Exception as exc:
        print("打不开 %s：%s" % (args.port, exc), file=sys.stderr)
        return 1

    needles = [item.strip() for item in args.grep.replace("，", ",").split(",")
               if item.strip()]
    deadline = None if args.seconds <= 0 else time.time() + args.seconds
    noise = ("SystemInfo: free sram",)
    buf = ""
    print("📡 %s @ %d，%s" % (
        args.port, args.baud,
        "一直读（Ctrl-C 结束）" if deadline is None else "读 %g 秒" % args.seconds,
    ), flush=True)
    try:
        while deadline is None or time.time() < deadline:
            chunk = port.read(4096)
            if not chunk:
                continue
            buf += chunk.decode("utf-8", "replace")
            while "\n" in buf:
                line, buf = buf.split("\n", 1)
                line = line.rstrip("\r")
                if not line.strip():
                    continue
                if not args.raw and any(item in line for item in noise):
                    continue
                if needles and not any(item in line for item in needles):
                    continue
                print(line, flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            port.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
