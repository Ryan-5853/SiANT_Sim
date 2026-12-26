"""Strict v1 input and result handling. No hardware access and no external packages."""
import json
import os
import re
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory


class Invalid(Exception):
    def __init__(self, code, field, message, owners=(), candidates=(), *, status=2):
        super().__init__(message)
        self.error = dict(code=code, field=field, message=message,
                          owners=list(owners), candidates=list(candidates))
        self.status = status


def fields(obj, path, required):
    if type(obj) is not dict:
        raise Invalid("TYPE", path, "需要 JSON 对象")
    keys = set(required.split())
    for key in sorted(keys - obj.keys()):
        raise Invalid("MISSING", f"{path}.{key}", "缺少字段")
    for key in sorted(obj.keys() - keys):
        raise Invalid("UNKNOWN", f"{path}.{key}", "未支持该字段")
    return obj


def number(value, path, lo, hi):
    if type(value) is not int or not lo <= value <= hi:
        raise Invalid("RANGE", path, f"需要 {lo}..{hi} 之间的整数，实际 {value!r}")
    return value


def identifier(value, path):
    if type(value) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", value):
        raise Invalid("ID", path, "需要 1..64 位字母、数字、点、下划线或短横线，首位为字母或数字")
    return value


def choose(value, path, *choices, code="UNSUPPORTED"):
    if not any(type(value) is type(v) and value == v for v in choices):
        raise Invalid(code, path, f"不支持 {value!r}，可选 {choices!r}", candidates=choices)
    return value


def fixed(obj, path, **values):
    for key, value in values.items():
        choose(obj[key], f"{path}.{key}", value)


def parse_json(raw, kind, path):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise Invalid("DUPLICATE", f"{kind}.{key}", f"{path} 中重复定义 {key}")
            result[key] = value
        return result

    def reject(value):
        raise ValueError(f"非法数字 {value}")

    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs,
                          parse_constant=reject, parse_float=reject)
        json.dumps(data, ensure_ascii=False).encode("utf-8")
    except (ValueError, RecursionError) as exc:
        raise Invalid("JSON", kind, f"{path} 无效 UTF-8 JSON，{exc}") from exc
    return data


def load(path, kind, keys):
    try:
        data = parse_json(path.read_bytes(), kind, path)
    except OSError as exc:
        raise Invalid("INPUT", kind, f"{path} 读取失败，{exc}", status=5) from exc
    fields(data, kind, "schema_version " + keys)
    choose(data["schema_version"], f"{kind}.schema_version", 1)
    return data


def inputs(target_path):
    target = load(target_path, "target", "target_id node_id board firmware")
    identifier(target["target_id"], "target.target_id")
    number(target["node_id"], "target.node_id", 0, 31)

    def reference(name):
        ref = target[name]
        if type(ref) is not str or not ref or "\x00" in ref or Path(ref).is_absolute():
            raise Invalid("PATH", "target." + name, "需要相对于目标文件的路径")
        return target_path.parent / ref

    board = load(reference("board"), "board",
                 "board_id revision synthetic device clock debug reserved_pins wiring command dma memory")
    identifier(board["board_id"], "board.board_id")
    identifier(board["revision"], "board.revision")
    choose(board["synthetic"], "board.synthetic", True)
    device = fields(board["device"], "board.device", "part package supply vdd_mv silicon_revision")
    fixed(device, "board.device", part="STM32H723ZET6", package="LQFP144", supply="LDO",
          vdd_mv=3300, silicon_revision="unverified")
    fw = load(reference("firmware"), "firmware",
              "profile backend isa optimization axi_pool_bytes dtcm_pool_bytes stack_bytes cache")
    if fw["profile"] in ("data", "inference"):
        raise Invalid("NO_FABRIC", "firmware.profile", "缺少交换协议及相应驱动，仅支持 command",
                      candidates=["command"])
    choose(fw["profile"], "firmware.profile", "command")
    fixed(fw, "firmware", backend="native", isa="0.1", cache="off")
    choose(fw["optimization"], "firmware.optimization", "-Os", "-O2")
    return {"target": target, "board": board, "firmware": fw}


def encode(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def export(folder, report):
    for key in ("resolved", "resources", "hardware", "capabilities"):
        (folder / (key + ".json")).write_text(encode(report[key]), encoding="utf-8")


@contextmanager
def publish(destination):
    """POSIX rename refuses a nonempty destination, including a concurrently published one."""
    destination = Path(destination).absolute()
    if destination.is_symlink() or (destination.exists() and
                                    (not destination.is_dir() or any(destination.iterdir()))):
        raise Invalid("OUTPUT_CONFLICT", "output", f"{destination} 必须是新目录或空目录，已保留原内容")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".siant-fw-", dir=destination.parent) as temp:
        stage = Path(temp) / "result"
        stage.mkdir()
        yield stage
        os.rename(stage, destination)
