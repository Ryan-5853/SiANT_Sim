"""Check the fixed native archive in memory before offering it to a browser."""
import io
import json
import re
import stat
import sys
import zipfile


def inspect(raw):
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("oversized archive")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        items = archive.infolist()
        if (not 1 <= len(items) <= 128 or len(set(archive.namelist())) != len(items)
                or sum(item.file_size for item in items) > 8 * 1024 * 1024):
            raise ValueError("invalid archive contents")
        for item in items:
            if not stat.S_ISREG(item.external_attr >> 16) or not re.fullmatch(
                    r"project/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,100}\.(?:c|h|S|txt|cmake|md|py|json|ld)", item.filename):
                raise ValueError("unexpected archive entry")
        if archive.testzip() or 'project/CMakeLists.txt' not in archive.namelist():
            raise ValueError("incomplete project")
        manifest = json.loads(archive.read("project/manifest.json"))
        cap = json.loads(archive.read("project/capabilities.json"))
        if (cap["build_id"] != manifest["build_id"] or cap["target_id"] != "node0"
                or cap["board_id"] != "h723-lab" or cap["hardware_verified"] is not False
                or cap["deployable"] is not False or cap["synthetic"] is not True):
            raise ValueError("unexpected build identity")
        return {"build_id": cap["build_id"]}


if __name__ == "__main__":
    print(json.dumps(inspect(sys.stdin.buffer.read(4 * 1024 * 1024 + 1))))
