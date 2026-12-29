"""USART2 framing, applied temperature plan and run file ownership."""

from binascii import crc_hqx
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

MASK32 = 0xFFFFFFFF
WAITING_FOR_REGION = 4
# Firmware IH_FAULT_TEMP_LOST and IH_FAULT_WORKPIECE_HOT.
TEMPERATURE_FAULTS = (1 << 1) | (1 << 8)
PIPE_STAGES = ((40, 60), (30, 30))


def drive_message(fields, status):
    """Decode 120224/120225 diagnostics without changing run or ROI state."""
    if len(fields) != 11 or fields[0] != "D" or status is None:
        raise ValueError("drive packet")
    run, tick, state, blocks, bus, pwm, track, error, reject, quality = map(int, fields[1:])
    if (run != status.run or not 0 <= tick <= MASK32 or ((tick-status.now_ms) & MASK32) > 500
            or state not in range(6) or not 0 <= blocks < 8192 or not -1 <= bus <= 10000
            or pwm not in (0, 1) or track not in range(6) or error not in range(6)
            or reject not in range(13) or not 0 <= quality <= 1000
            or (state == 3) != bool(status.faults)
            or (state in (1, 2, 4, 5)) != status.recording):
        raise ValueError("drive values")
    voltage = f"母线 {bus/10:.1f} V" if bus >= 0 else "母线缺测"
    if status.faults:
        if status.faults & 4 and error == 1 and reject == 9:
            detail = f"电流基波质量 {quality/1000:.3f}，要求 ≥ 0.700"
        elif status.faults & 4:
            detail = ("锁相故障", "相位信号无效", "搜频范围不足", "锁相超时",
                      "相位越界", "PWM 设置失败")[error]
        elif status.faults & 0x1000:
            detail = ("功率保护", "功率反馈无效", "持续负功率读数，保护停机", "PWM 设置失败",
                      "功率超限", "功率设置无效")[error]
            if reject == 9:
                detail += f" · 电流基波质量 {quality/1000:.3f}，要求 ≥ 0.700"
        else:
            detail = f"保护停机 0x{status.faults:X}"
        return f"故障时{voltage} · {detail}"
    if blocks:
        labels = ((1024, "请核对两段温度并重新应用参数"), (2048, "搜频下限须 ≤ 30，上限须 > 30 kHz"),
                  (4096, "管件启动范围 25–30 V"), (1, "保护参数无效"), (2, "ADC 未就绪"),
                  (4, "母线采样无效"), (8, "欠压"), (16, "过压"), (32, "过流"),
                  (64, "硬件保护"), (128, "故障未复位"), (256, "屏幕离线"), (512, "状态忙"))
        return f"{voltage} · 禁止启动 · " + "、".join(t for bit, t in labels if blocks & bit)
    if pwm:
        detail = ("待机", "软启动", "搜频", "捕获相位", "已锁相", "锁相失败")[track]
        return f"{voltage} · PWM 已使能 · {detail}"
    return f"{voltage} · PWM 已关闭 · " + ("待机", "预充", "等待使能", "故障",
                                         "等待加热需求", "等待本轮测温")[state]


def frame(text):
    body = text.encode("ascii")
    return b"$" + body + f"*{crc_hqx(body, 0xFFFF):04X}\n".encode("ascii")


class Decoder:
    def __init__(self):
        self.buffer = bytearray()
        self.active = False

    def feed(self, stream):
        for byte in stream:
            if byte == 36:
                self.buffer.clear()
                self.active = True
            elif self.active and byte == 10:
                self.active = False
                body, sep, checksum = self.buffer.rpartition(b"*")
                if sep and len(checksum) == 4 and all(c in b"0123456789ABCDEF" for c in checksum):
                    if crc_hqx(body, 0xFFFF) == int(checksum, 16):
                        yield body.decode("ascii").split(",")
            elif self.active and 32 <= byte <= 126 and len(self.buffer) < 80:
                self.buffer.append(byte)
            elif byte != 13:
                self.active = False


@dataclass(frozen=True)
class Status:
    run: int
    recording: bool
    start_ms: int
    now_ms: int
    faults: int
    revision: int
    target_c: Optional[int] = None
    thermal_phase: int = 0

    @property
    def elapsed(self):
        return ((self.now_ms - self.start_ms) & MASK32) / 1000

    @property
    def waiting_for_region(self):
        return self.recording and self.thermal_phase == WAITING_FOR_REGION

    @property
    def needs_temperature_to_reset(self):
        return bool(self.faults & TEMPERATURE_FAULTS)

    @classmethod
    def parse(cls, fields):
        if len(fields) not in (7, 9) or fields[0] != "S":
            raise ValueError("status")
        values = [int(n, 16 if i == 4 else 10) for i, n in enumerate(fields[1:7])]
        if not all(0 <= n <= MASK32 for n in values) or values[1] not in (0, 1):
            raise ValueError("status values")
        target, phase = map(int, fields[7:]) if len(fields) == 9 else (0, 0)
        if not 0 <= target <= 999 or not 0 <= phase <= WAITING_FOR_REGION:
            raise ValueError("temperature stage")
        return cls(values[0], bool(values[1]), *values[2:], target or None, phase)


class Plan:
    def __init__(self):
        self.revision = None
        self.count = 0
        self.parts = {}
        self.stages = ()

    def expect(self, revision):
        if revision != self.revision:
            self.revision = revision
            self.count = 0
            self.parts.clear()
            self.stages = ()

    def consume(self, fields):
        if len(fields) != 6 or fields[0] != "P":
            return False
        revision, index, count, temperature, seconds = map(int, fields[1:])
        if (revision != self.revision or not 0 <= index < count <= 12 or
                not 1 <= temperature <= 999 or not 1 <= seconds <= 9999):
            return False
        if count != self.count:
            self.count = count
            self.parts.clear()
        self.parts[index] = (temperature, seconds)
        if len(self.parts) == count:
            stages = tuple(self.parts[i] for i in range(count))
            if stages != self.stages:
                self.stages = stages
                return True
        return False


def setpoint(stages, elapsed):
    for temperature, seconds in stages:
        elapsed -= seconds
        if elapsed < 0:
            return temperature
    return stages[-1][0] if stages else None


class Recording:
    """A real run owns one continuously flushed TXT, including missing samples."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.file = None
        self.path = None
        self.key = None
        self.stages = ()
        self.last_elapsed = -1.0

    def observe(self, status, stages):
        key = status.run, status.start_ms
        if not status.recording:
            if status.faults:
                self.finish(f"板端故障 0x{status.faults:X}")
            else:
                self.finish("温控程序完成" if status.thermal_phase == 3 else "HMI 停止")
            return False
        if self.file is not None and self.key == key:
            self.set_plan(stages)
            return False
        self.finish("下一次加热")
        self.folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        self.path = self.folder / f"CFRP_{stamp}_run{status.run}.txt"
        self.file = self.path.open("x", encoding="utf-8-sig", newline="\n")
        self.key = key
        self.stages = ()
        self.last_elapsed = -1.0
        self.file.write(f"# 加热记录 {datetime.now().isoformat(timespec='seconds')}\n")
        self.set_plan(stages)
        self.file.write("时间_s\t设定_℃\t平均_℃\t最高_℃\t最低_℃\t来源\n")
        self.file.flush()
        return True

    def set_plan(self, stages):
        if self.file is not None and stages and stages != self.stages:
            self.stages = tuple(stages)
            self.note("设定 " + " / ".join(f"{t}℃×{s}s" for t, s in stages))

    def note(self, note):
        if self.file is not None:
            self.file.write(f"# {note}\n")
            self.file.flush()

    def append(self, seconds, stats, source, target=None):
        if self.file is None or seconds <= self.last_elapsed:
            return False
        if target is None:
            target = setpoint(self.stages, seconds)
        temperatures = (target, *(stats if stats is not None else (None, None, None)))
        values = "\t".join("" if v is None else f"{v:.2f}" for v in temperatures)
        self.file.write(f"{seconds:.3f}\t{values}\t{source}\n")
        self.file.flush()
        self.last_elapsed = seconds
        return True

    def finish(self, reason):
        if self.file is not None:
            try:
                self.note(reason)
            finally:
                self.file.close()
                self.file = None
