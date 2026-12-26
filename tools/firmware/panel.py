"""Read-only, fixed-sample interface for the native H723 resource panel."""
from copy import deepcopy
from pathlib import Path

from config import Invalid, choose, fields, inputs, parse_json
from h723 import PINS, resolve
from project import identity

SAMPLE = Path(__file__).resolve().parents[2] / "configs/targets/node0.json"
# Public field -> fixed path within the board, selectable values.
CONTROLS = {
    "rx_stream": (("dma", "rx", "stream"), tuple(range(8))),
    "tx_stream": (("dma", "tx", "stream"), tuple(range(8))),
    "rx_pin": (("command", "rx", "pin"), PINS["rx"]),
    "tx_pin": (("command", "tx", "pin"), PINS["tx"]),
    "uart_source": (("clock", "uart_source"), ("PLL2_Q", "PCLK1")),
    "baud": (("command", "baud"), (115200, 921600, 1000000, 3000000)),
    "timeout_ms": (("command", "timeout_ms"), (20, 50, 100)),
}


def differences(before, after, field=""):
    if type(before) is dict and type(after) is dict:
        for key in sorted(before.keys() | after.keys()):
            name = field + "." + key if field else key
            yield from differences(before.get(key), after.get(key), name)
    elif before != after:
        yield dict(field=field, before=before, after=after)


def preview(stream, *, for_archive=False):
    raw = stream.read(8193)
    if len(raw) > 8192:
        raise Invalid("SIZE", "preview", "配置预览最多 8192 B")
    request = parse_json(raw, "preview", "stdin")
    pinned = for_archive and type(request) is dict and "expected_input_sha256" in request
    fields(request, "preview", "schema_version sample settings" + (" expected_input_sha256" if pinned else ""))
    choose(request["schema_version"], "schema_version", 1)
    choose(request["sample"], "sample", "h723-lab")
    report = candidate(request["settings"])
    if pinned and request["expected_input_sha256"] != report["input_sha256"]:
        raise Invalid("STALE_PREVIEW", "expected_input_sha256", "当前配置或生成工具已变更，请重新预览")
    return report


def candidate(selected):
    if type(selected) is not dict:
        raise Invalid("TYPE", "settings", "需要 JSON 对象")
    for name in selected:
        if name not in CONTROLS:
            raise Invalid("UNKNOWN", "settings." + name, "不支持该配置项")
    data = inputs(SAMPLE)
    board = data["board"]
    choose(board["board_id"], "board.board_id", "h723-lab")
    baseline = resolve(deepcopy(data))
    original, settings, choices = {}, {}, {}
    for name, (path, options) in CONTROLS.items():
        item = board
        for key in path[:-1]:
            item = item[key]
        field = "board." + ".".join(path)
        original[name] = item[path[-1]]
        value = selected.get(name, original[name])
        choose(value, field, *options, code="PIN" if name.endswith("_pin") else "UNSUPPORTED")
        item[path[-1]] = settings[name] = value
        choices[name] = list(options)

    report = resolve(data)
    fingerprint, _ = identity(report)
    report.update(sample=board["board_id"], choices=choices, settings=settings,
                  changes=list(differences(original, settings)),
                  resource_changes=list(differences(baseline["resources"], report["resources"])),
                  input_sha256=fingerprint, deployable=False, hardware_verified=False)
    return report


def project_archive(stream):
    """Generate only from native whitelist values. Never accept a filename or tool argument."""
    from io import BytesIO
    from tempfile import TemporaryDirectory
    from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo
    from project import generate

    report = preview(stream, for_archive=True)
    fingerprint, hashes = identity(report)
    if fingerprint != report["input_sha256"]:
        raise Invalid("SOURCE_CHANGED", "project", "生成过程中源文件发生变化")
    archive = BytesIO()
    with TemporaryDirectory() as tmp, ZipFile(archive, "w") as output:
        project = generate(Path(tmp), report, fingerprint, hashes)
        for path in sorted(project.iterdir()):
            item = ZipInfo("project/" + path.name)
            item.external_attr = 0o100644 << 16
            output.writestr(item, path.read_bytes(), compress_type=ZIP_DEFLATED)
    return archive.getvalue()
