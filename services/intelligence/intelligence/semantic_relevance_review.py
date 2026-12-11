"""Private offline relevance review, not automatic equivalence or commercial approval."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from .catalog_export_input import combine, read, EXPORT_MAX
from .demand_trends import fields, unique_object
from .international_product_match import search, prepare
from .international_semantic_match import SemanticIndex, MAX_QUERIES, time_checked

THRESHOLDS = (0.70, 0.75, 0.80, 0.85)
METHODS = ("lexical",) + tuple(f"hybrid-{x:.2f}" for x in THRESHOLDS)
LANGUAGES = ("es", "en", "pt", "de")
LABELS = ("relevant", "irrelevant", "uncertain")
PACKET_MAX = 16 * 1024 * 1024
PRIVATE_FLAGS = dict(commercial_authorized=False, dispatch_authorized=False,
                     equivalence_confirmed=False, similarity_calibrated=False,
                     catalog_coverage_verified=False)


def parse(raw, cap):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= cap:
        raise ValueError("Input size")
    return json.loads(raw, object_pairs_hook=unique_object)


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def case_input(raw):
    cases = parse(raw, 512 * 1024)
    if not isinstance(cases, list) or not 1 <= len(cases) <= MAX_QUERIES:
        raise ValueError("Case scope")
    for case in cases:
        fields(case, ("language", "query"))
        if case["language"] not in LANGUAGES:
            raise ValueError("Language")
        prepare(case["query"])
    if len({c["query"]["query_ref"] for c in cases}) != len(cases):
        raise ValueError("Duplicate query")
    return cases


def collect(export_raw, cases_raw, encoder_factory, *, now, cache_path=None, vectorized=False):
    """Validate operator export before loading the local model; fixed review time."""
    cases = case_input(cases_raw)
    data = json.loads(combine(export_raw, encode([c["query"] for c in cases]), now=now))
    export_sha = hashlib.sha256(export_raw).hexdigest()
    rows = data["rows"]
    if not rows:
        raise ValueError("Empty export")
    encoder = encoder_factory()
    if cache_path is not None:
        from .semantic_vector_cache import CachedPassages
        with CachedPassages(cache_path, encoder) as cache:
            index = SemanticIndex(rows, cache, now=now, vectorized=vectorized)
    else:
        index = SemanticIndex(rows, encoder, now=now, vectorized=vectorized)
    if not index._docs:
        raise ValueError("No fresh observations")
    output = []
    for case in cases:
        q = case["query"]
        results = {"lexical": search(q, rows, now=now)}
        for threshold in THRESHOLDS:
            results[f"hybrid-{threshold:.2f}"] = index.retrieve(
                q, now=now, min_cosine=threshold)
        rankings, pool = {}, {}
        for name, result in results.items():
            candidates = result["candidates"]
            rankings[name] = [c["identity"] for c in candidates]
            for c in candidates:
                item = {k: c[k] for k in ("identity", "digest", "observed_at",
                                         "external_id", "title", "store")}
                if item["identity"] in pool and pool[item["identity"]] != item:
                    raise ValueError("Observation binding changed")
                pool[item["identity"]] = item
        output.append(dict(language=case["language"], query=q, rankings=rankings,
                           pool=[pool[k] for k in sorted(pool)],
                           variant_conflicts=results["lexical"]["variant_conflicts"]))
    packet = dict(schema="bakata-semantic-review-pool-v1", as_of=now,
                  export_sha256=export_sha, snapshot_sha256=index.snapshot_sha256,
                  model_ref=index.model_ref, scanned=index.scanned,
                  indexed=len(index._docs), cases=output, **PRIVATE_FLAGS)
    if len(encode(packet)) > PACKET_MAX:
        raise ValueError("Review pool size")
    return packet


def validated_pool(raw):
    packet = parse(raw, PACKET_MAX)
    fields(packet, ("schema", "as_of", "export_sha256", "snapshot_sha256",
                    "model_ref", "scanned", "indexed", "cases", *PRIVATE_FLAGS))
    if packet["schema"] != "bakata-semantic-review-pool-v1" or any(
            packet[k] is not False for k in PRIVATE_FLAGS):
        raise ValueError("Review scope")
    time_checked(packet["as_of"])
    cases = packet["cases"]
    if not isinstance(cases, list) or not 1 <= len(cases) <= MAX_QUERIES:
        raise ValueError("Case scope")
    by_query = {}
    for case in cases:
        fields(case, ("language", "query", "rankings", "pool", "variant_conflicts"))
        if case["language"] not in LANGUAGES:
            raise ValueError("Language")
        prepare(case["query"])
        qref = case["query"]["query_ref"]
        if qref in by_query:
            raise ValueError("Duplicate query")
        if not isinstance(case["pool"], list) or len(case["pool"]) > len(METHODS)*20:
            raise ValueError("Pool size")
        ids = set()
        for item in case["pool"]:
            fields(item, ("identity", "digest", "observed_at", "external_id", "title", "store"))
            ident = item["identity"]
            if not isinstance(ident, str) or len(ident) != 64 or any(
                    ch not in "0123456789abcdef" for ch in ident) or ident in ids:
                raise ValueError("Pool identity")
            ids.add(ident)
        fields(case["rankings"], METHODS)
        union = set()
        for ranking in case["rankings"].values():
            if not isinstance(ranking, list) or len(ranking) > 20 or len(set(ranking)) != len(ranking):
                raise ValueError("Ranking")
            union.update(ranking)
        if union != ids:
            raise ValueError("Ranking pool mismatch")
        by_query[qref] = (case, ids)
    return packet, by_query


def label_template(packet_raw):
    _, by_query = validated_pool(packet_raw)
    return dict(schema="bakata-semantic-judgments-v1",
                packet_sha256=hashlib.sha256(packet_raw).hexdigest(),
                judgments=[dict(query_ref=q, identity=i, label="uncertain")
                           for q, (_, ids) in by_query.items() for i in sorted(ids)])


def ratio(n, d):
    return round(n/d, 6) if d else None


def score(packet_raw, labels_raw):
    packet, by_query = validated_pool(packet_raw)
    labels = parse(labels_raw, PACKET_MAX)
    fields(labels, ("schema", "packet_sha256", "judgments"))
    if labels["schema"] != "bakata-semantic-judgments-v1" or labels["packet_sha256"] != hashlib.sha256(packet_raw).hexdigest():
        raise ValueError("Judgments must bind exact review packet bytes")
    known = {}
    judgments = labels["judgments"]
    if not isinstance(judgments, list) or len(judgments) > MAX_QUERIES*len(METHODS)*20:
        raise ValueError("Judgment scope")
    for j in judgments:
        fields(j, ("query_ref", "identity", "label"))
        q, i, label = j["query_ref"], j["identity"], j["label"]
        if q not in by_query or i not in by_query[q][1] or label not in LABELS or (q,i) in known:
            raise ValueError("Invalid or duplicate judgment")
        known[q,i] = label
    groups = {}
    for language in ("all", *LANGUAGES):
        members = [(q,c,ids) for q,(c,ids) in by_query.items()
                   if language == "all" or c["language"] == language]
        if not members:
            continue
        relevant = sum(known.get((q,i)) == "relevant" for q,_,ids in members for i in ids)
        irrelevant = sum(known.get((q,i)) == "irrelevant" for q,_,ids in members for i in ids)
        total = sum(len(ids) for _,_,ids in members)
        metrics = {}
        for method in METHODS:
            per_k = {}
            for k in (5, 10, 20):
                returned = tp = fp = 0
                recall = []
                for q,c,ids in members:
                    chosen = c["rankings"][method][:k]
                    yes = sum(known.get((q,i)) == "relevant" for i in chosen)
                    no = sum(known.get((q,i)) == "irrelevant" for i in chosen)
                    pool_yes = sum(known.get((q,i)) == "relevant" for i in ids)
                    returned += len(chosen)
                    tp += yes
                    fp += no
                    if pool_yes:
                        recall.append(yes/pool_yes)
                unknown = returned - tp - fp
                per_k[str(k)] = dict(returned=returned, relevant=tp, irrelevant=fp,
                    unknown=unknown, judged_coverage=ratio(tp+fp, returned),
                    precision_among_judged=ratio(tp,tp+fp),
                    precision_lower_bound=ratio(tp,returned),
                    precision_upper_bound=ratio(tp+unknown,returned),
                    known_pool_recall_macro=ratio(sum(recall),len(recall)),
                    recall_queries=len(recall))
            metrics[method] = per_k
        groups[language] = dict(queries=len(members), pooled_pairs=total, relevant=relevant,
                                irrelevant=irrelevant, unknown=total-relevant-irrelevant,
                                judged_coverage=ratio(relevant+irrelevant,total), methods=metrics)
    return dict(schema="bakata-semantic-review-report-v1", packet_sha256=labels["packet_sha256"],
                model_ref=packet["model_ref"], snapshot_sha256=packet["snapshot_sha256"],
                status="exploratory-review-only", absolute_recall_verified=False,
                independent_holdout_verified=False, threshold_selected=None,
                groups=groups, **PRIVATE_FLAGS)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("collect")
    for name in ("catalog", "cases", "model-dir"):
        c.add_argument("--"+name, required=True)
    c.add_argument("--cache-db")
    t = sub.add_parser("template")
    t.add_argument("--packet", required=True)
    s = sub.add_parser("score")
    s.add_argument("--packet", required=True)
    s.add_argument("--judgments", required=True)
    args = p.parse_args()
    try:
        if args.command == "collect":
            from .local_onnx_e5 import LocalOnnxE5
            result = collect(read(args.catalog, EXPORT_MAX), read(args.cases, 512*1024),
                lambda: LocalOnnxE5(args.model_dir), now=int(datetime.now(timezone.utc).timestamp()),
                cache_path=args.cache_db, vectorized=True)
        elif args.command == "template":
            result = label_template(read(args.packet, PACKET_MAX))
        else:
            result = score(read(args.packet, PACKET_MAX), read(args.judgments, PACKET_MAX))
        print(encode(result).decode("utf-8"))
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError, OSError, RuntimeError, ImportError):
        p.exit(1, "Semantic review refused; inspect private inputs locally.\n")


if __name__ == "__main__":
    main()
