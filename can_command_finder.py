#!/usr/bin/env python3
import os
import time
import argparse
import threading
import can


def parse_candump_line(line):
    line = line.strip()
    if not line:
        raise ValueError

    end_ts = line.find(')')
    timestamp = float(line[1:end_ts])

    rest = line[end_ts+1:].strip()
    parts = rest.split()
    id_data = parts[1]

    can_id_str, data_str = id_data.split('#', 1)
    can_id = int(can_id_str, 16)

    is_extended = can_id > 0x7FF

    if data_str == 'R':
        data = bytearray()
        is_remote = True
    else:
        data = bytes.fromhex(data_str)
        is_remote = False

    msg = can.Message(
        arbitration_id=can_id,
        data=data,
        is_extended_id=is_extended,
        is_remote_frame=is_remote,
        timestamp=timestamp
    )
    return timestamp, line, msg


# ================= 读取日志（带行号） =================

def load_log(path):
    frames = []
    with open(path, 'r') as f:
        for idx, line in enumerate(f, 1):  # ⭐ 行号
            try:
                ts, raw, msg = parse_candump_line(line)
                frames.append((ts, raw, msg, idx))
            except:
                continue
    return frames


def get_line_range(frames):
    if not frames:
        return "0-0"
    return f"{frames[0][3]}-{frames[-1][3]}"


# ================= 发送 =================

def send_frames(frames, interface, delay, path, use_timing=False, loop=False):
    if not frames:
        return

    bus = can.interface.Bus(channel=interface, bustype='socketcan')

    delay_sec = delay / 1000.0
    loop_count = 0
    stop_flag = {"stop": False}

    line_range = get_line_range(frames)

    if loop:
        def wait_input():
            input()
            stop_flag["stop"] = True

        t = threading.Thread(target=wait_input)
        t.daemon = True
        t.start()

        print(f"[*] [PATH {path}] lines={line_range} Loop mode... Press ENTER to stop")
    else:
        print(f"[*] [PATH {path}] lines={line_range} Single run")

    try:
        while True:
            loop_count += 1
            print(f"[*] [PATH {path}] lines={line_range} Loop {loop_count}")

            prev_ts = None

            for ts, _, msg, _ in frames:

                try:
                    if use_timing and prev_ts is not None:
                        dt = ts - prev_ts
                        if dt > 0:
                            dt = min(dt, 0.05)  # 防止异常卡死
                            time.sleep(dt)

                    bus.send(msg)

                except can.CanError:
                    time.sleep(0.01)
                    continue

                time.sleep(delay_sec)
                prev_ts = ts

                if stop_flag["stop"]:
                    break

            if not loop:
                break

            if stop_flag["stop"]:
                break

            time.sleep(0.01)

    finally:
        bus.shutdown()
        print(f"[*] [PATH {path}] Finished after {loop_count} loops.")


# ================= 输入 =================

def ask_action(path):
    while True:
        a = input(f"[PATH {path}] Trigger? (y/n/r): ").strip().lower()
        if a in ('y', 'yes'):
            return 'y'
        if a in ('n', 'no'):
            return 'n'
        if a in ('r', 'replay'):
            return 'r'


def test_with_retry(frames, interface, delay, path, use_timing, loop):
    while True:
        send_frames(frames, interface, delay, path, use_timing, loop)
        action = ask_action(path)

        if action == 'r':
            print(f"[PATH {path}] Replaying...")
            continue
        return action == 'y'


# ================= 分组 =================

def group_by_id(frames):
    groups = {}
    for item in frames:
        msg = item[2]
        groups.setdefault(msg.arbitration_id, []).append(item)
    return groups


# ================= 核心算法 =================

def find_min_trigger(frames, interface, delay, path="1",
                     use_timing=False, loop=False,
                     already_triggered=False,
                     smart=False, max_num=100, max_group=8):

    line_range = get_line_range(frames)
    print(f"\n[TEST] PATH={path} lines={line_range} size={len(frames)}")

    if not already_triggered:
        if not test_with_retry(frames, interface, delay, path, use_timing, loop):
            return frames, False

    if len(frames) == 1:
        return frames, True

    groups = group_by_id(frames)

    # ===== 智能分组 =====
    if smart and len(frames) <= max_num and len(groups) <= max_group:
        print(f"[SMART] Enabled (frames={len(frames)}, ids={len(groups)})")

        for can_id, group_frames in groups.items():
            id_str = f"{can_id:08x}"
            new_path = f"{path}:{id_str}"

            if test_with_retry(group_frames, interface, delay, new_path, use_timing, loop):
                return find_min_trigger(
                    group_frames, interface, delay,
                    new_path, use_timing, loop,
                    already_triggered=True,
                    smart=smart,
                    max_num=max_num,
                    max_group=max_group
                )

        return frames, True

    # ===== 二分 =====
    mid = len(frames) // 2
    left = frames[:mid]
    right = frames[mid:]

    left_path = path + "1"
    if test_with_retry(left, interface, delay, left_path, use_timing, loop):
        return find_min_trigger(
            left, interface, delay,
            left_path, use_timing, loop,
            already_triggered=True,
            smart=smart,
            max_num=max_num,
            max_group=max_group
        )

    right_path = path + "2"
    if test_with_retry(right, interface, delay, right_path, use_timing, loop):
        return find_min_trigger(
            right, interface, delay,
            right_path, use_timing, loop,
            already_triggered=True,
            smart=smart,
            max_num=max_num,
            max_group=max_group
        )

    return frames, True


# ================= main =================

def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("logfile")
    parser.add_argument("interface", nargs='?', default="can0")

    parser.add_argument("--delay", type=float, default=1.0,
                        help="Delay between frames (ms)")

    parser.add_argument("--use-timing", action="store_true",
                        help="Use original timing")

    parser.add_argument("--loop", action="store_true",
                        help="Loop sending until Enter")

    parser.add_argument("--smart", action="store_true",
                        help="Enable smart grouping")

    parser.add_argument("--max-num", type=int, default=100,
                        help="Max frame count for grouping")

    parser.add_argument("--max-group", type=int, default=8,
                        help="Max ID group count")

    args = parser.parse_args()

    if not os.path.isfile(args.logfile):
        print("Log file not found")
        return

    frames = load_log(args.logfile)
    if not frames:
        print("No valid frames")
        return

    result, triggered = find_min_trigger(
        frames,
        args.interface,
        args.delay,
        path="1",
        use_timing=args.use_timing,
        loop=args.loop,
        smart=args.smart,
        max_num=args.max_num,
        max_group=args.max_group
    )

    if triggered:
        print("\n=== RESULT ===")
        print(f"Lines: {get_line_range(result)}")

    for _, line, _, _ in result:
        print(line)


if __name__ == "__main__":
    main()