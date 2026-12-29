"""Reconcile the packaged files with the results reported by the original Linux lab."""
from xml.etree import ElementTree as ET

import numeric_results
import raw_inputs
import release_evidence as ev
import release_checks as qa
import render
from release_checks import identical, require

VIEWS = (1440, 390, 320, 768)
EXPECTED = dict(engine="chromium", widths=[1440, 320], sessions=8, round_trips=2,
                models=6, records=218, routes=24, full_segment_routes=3,
                unique_segment_positions=1725, overlap_positions=27)


def crosscheck(cases, revision, review, host, archive_bytes, cache, storage):
    # The web tests read the actual archives during CTest. Validate against
    # the freshly reassembled copy, including the board and HTML digests.
    document, raw = numeric_results.report(cases, "lab_review")
    expected = dict(schema="siant-lab-review-1", revision=revision, review=review, host=host,
                    offline_widths=list(VIEWS), hardware_verified=False, deployable=False,
                    archive_bytes=archive_bytes, session_files=312, manager=EXPECTED)
    require(identical(document, expected), "published data differ from the tested delivery")
    require(host["files"] == 313 and host["sessions"] == 8 and host["shared_transcripts"] == 136,
            "incomplete paired sessions")

    summary = qa.test_output(cases, "generation_archive").strip()
    require(review["transcripts"] == 508 and summary ==
            review["generation_sha256"]+"  508 transcripts, 218 reviewed runs, JSON evidence only",
            "generation archive does not match lab replay")

    kv, _ = numeric_results.report(cases, "kv_cross_512")
    require(identical(kv, dict(sha256=render.CACHE_PIN, **cache["totals"])) and
            cache["w8_rx0_through"] == 511 and kv["pages"] == 192 and
            kv["route_positions"] == 3072 and kv["routes"] == 6, "cache replay does not match")
    original, _ = numeric_results.report(cases, "raw_inputs")
    require(identical(original, storage), "original checkpoints, KV or logs do not match their archive")
    return dict(raw_inputs=original, lab_review_sha256=render.sha(raw), host_bytes=archive_bytes, session_files=312,
                archive_replay=summary, offline_widths=list(VIEWS), manager=EXPECTED, cache_replay=kv)


def check(home, revision, review, host):
    cases = ET.parse(home/"acceptance/lab/ctest.xml").findall("testcase")
    cache = render.read(home/"evidence/runs"/render.CACHE_RECORD, render.CACHE_PIN)
    archive_bytes = sum(p.stat().st_size for p in qa.files(home/"evidence/host").values())
    evidence = home/"evidence"
    storage = raw_inputs.summary(raw_inputs.inventory(evidence/"runs", evidence/"host", ev.trusted()))
    return crosscheck(cases, revision, review, host, archive_bytes, cache, storage)
