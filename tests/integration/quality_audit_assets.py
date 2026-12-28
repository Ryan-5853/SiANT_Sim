"""Frozen source data for the SmolLM2 quality replay. No discovery by filename patterns."""
from hashlib import sha256
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REVISION = "93efa2f097d58c2a74874c7e644dbc9b0cee75a2"
SOURCE = "sources/smollm2-135m-93efa2f097d5"
CHANNEL = "smollm2-channel-v1"
ROW = "smollm2-w4-row-v1"
IMAGES = {
    "f32": "93efa2f097d5/f32",
    "w8": "93efa2f097d5/w8a8",
    "w4": "93efa2f097d5/w4a8",
    "channel8": CHANNEL+"/w8a8",
    "channel4": CHANNEL+"/w4a8",
    "row4": ROW+"/w4a8",
}
WEIGHTS = {
    "f32": "9056f31801140a6c7063b7ae535a19adf6fc5c913be712f3ba5c170c9ae3a694",
    "w8": "4a6089732f84f0c8a6ecebe06d1a74fb2a2cb5fccacc6de405dad23ba19dbd70",
    "w4": "5c5ee0be21e19404313117e987455b335a98647994b9ec583daae8eb52a2958c",
    "channel8": "8d3cd85956afd9d41077a799fc4c933df93cf1643c3173fa491273d932b74d7c",
    "channel4": "43d1161aa898153eb8e0f5b739be81dee189b17917accfb5e4c978fb7c2f72d7",
    "row4": "434b4a81ca10b2a7d13018853d8a252a4d454f20d5334a8e6db5b98634ff5220",
}
LEGACY = {
    "canonical": "quality-01.json",
    "channel8": CHANNEL+"/w8a8-quality.json",
    "channel4": CHANNEL+"/w4a8-quality.json",
    "row4": ROW+"/w4a8-quality.json",
}
REPORTS = {
    "canonical": "16056fd8da8c9e150b28aea71e15e2bba5cc0ef11da370d1b89404943066bf9f",
    "channel8": "0a44c73d371e84016b71e6effc2bcc4393dd19cc5da1d9ccc84edcfa2a7ebb4d",
    "channel4": "ce4f92ba28bd96fd2ac834d0d40d97567e9fd90044024de8aa50269c4d78ef6f",
    "row4": "81445d499356118d2df0458a434ac96a729e3087308f92528ba40232daca4b14",
}
CORPORA = {
    "smollm2-corpus.json": "06d0fa837309240ea57891f2a525b8da5a92e682bc8be1322a617386f1afef94",
    "channel-balance.json": "d012150724d6fb70fad7f32cfd9cbe6d5a8c016f25f00aa57830459fbb424dcc",
}
TABLES = {
    CHANNEL+"/search/search.json": "c62d9412bc5ebbb7a715520490c5059095e924c08caabe44162d5b409c3cbee7",
    CHANNEL+"/search/w8a8.json": "dce5c58461f510c7c1bec7e4189aad50e3ed0462a7aa07cb9981471a23d3f59e",
    CHANNEL+"/search/w4a8.json": "ef2f5aff20a1137129262e63bd4a9baa27f047e2e991e95e61ca690c9e85adca",
    ROW+"/search/search.json": "484a98aa40cc233d5ca3be5564c4343979d9dc7eadba64f1c41ff00fbdaf49b2",
    ROW+"/search/steps.f32": "a313e5d52af0e1daf8426f47c8eacdfd12cf93be218a38b1dbabd6c4db4c1d31",
}
MANIFESTS = {
    "f32": "6c604caa734b4a5658885ca8a06941c204aa9eb74da18f3ed9295fdb0caa2204",
    "w8": "10d5fdcf074a295dbbca149dddaf6847a6caa616e9c9ad6026f93b761646bcad",
    "w4": "4384a57bfd7955007a5fec88e6e9ccb1a7694e61f47cd8d6b55cfc7dce375fe1",
    "channel8": "06fcee28db0ba80c1793ab61a5afdffdf3cc612fc50a00f68a4a9830a010ffbc",
    "channel4": "c4c1a0f90f82589840e4e18137f802648d9063affb391b32ece0dbe75643c549",
    "row4": "c9f842f304a7941f76c77fbdf8db21c433ad598bd34923d27b3603fbe454c1e7",
}
THREADS = {"canonical": 2, "channel8": 2, "channel4": 2, "row4": 4}
PROMPT = [504, 3575, 282, 4649, 314]
VOCAB = 49152


def need(condition, text):
    if not condition:
        raise ValueError(text)


def canonical(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def locked(path, expected, limit=1 << 20):
    need(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= limit, "bad file "+str(path))
    data = path.read_bytes()
    need(sha256(data).hexdigest() == expected, "changed input "+str(path))
    return data


def old_reports(models):
    return {k: json.loads(locked(models/v, REPORTS[k])) for k, v in LEGACY.items()}


def sources():
    paths = [Path(__file__).resolve(), Path(__file__).with_name("smollm2_quality_audit.py"),
             ROOT/"tools/models/siant_image.py"]
    paths.extend(ROOT/"tools/reference"/(name+".py") for name in
                 ("smollm2_cpu", "smollm2_quality", "channel_quality", "channel_search", "row_quality", "row_search"))
    return {p.name: sha256(p.read_bytes()).hexdigest() for p in paths}
