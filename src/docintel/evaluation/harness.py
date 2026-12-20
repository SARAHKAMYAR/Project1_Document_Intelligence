"""Step 9: one evaluation harness for every configuration.

A Config fixes every setting (model, prompt strategy, context, chunking, post-processing,
verification, run tag). run() executes it on a list of contracts (all LLM calls cached, so
re-runs and multi-day runs resume), and measure() turns the outputs into all metrics:
span / value / presence quality (overall + per field), schema compliance, hallucination
(unsupported values), rejection (needs_review), failures, tokens, time, local compute.
Every measured run is appended to reports/experiments.jsonl with code + data fingerprints.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..chunking import chunk
from ..glossary import context
from ..llm import Gemini
from ..postprocess import Locator, process
from ..preprocess import clean
from ..prompts import FIELDS, build_examples, instructions, parse_answer, response_schema
from ..schema import RunInfo, Status
from ..validate import build_extraction, check_injection, check_structure, review_flags, verify
from .report import SCORED_VALUES, from_field_results, score_docs

ROOT = Path(__file__).resolve().parents[3]
VERSION = "step9-v1"
CACHE = ROOT / "data/interim/step9/llm_cache.jsonl"


@dataclass(frozen=True)
class Config:
    name: str
    model: str = "gemini-3.5-flash-lite"
    strategy: str = "schema_few_shot"
    context: str = "basic"
    chunking: str = "full"              # full | section (4k tokens + 400 overlap, merged)
    postprocess: bool = True            # Step 7: locate evidence, normalize, merge
    verify: bool = True                 # Step 8: remove values the evidence does not state
    verify_mode: str = "remove"         # Step 10: "flag" keeps values, only flags them (for OCR text)
    tag: str = ""                       # "" or "rep1" ...: same config, independent run (noise)

    def calls_key(self) -> tuple:
        """Configs that share LLM answers (ablations of post-processing reuse them)."""
        return (self.model, self.strategy, self.context, self.chunking, self.tag)


@dataclass
class DocResult:
    title: str
    raw: list                           # raw JSON per call
    errors: list[str]
    in_tok: int = 0
    out_tok: int = 0
    llm_seconds: float = 0.0            # sum of call times (sequential-equivalent)
    local_seconds: float = 0.0          # our own code: cleaning, locating, verifying
    struct_issues: int = 0
    fields: dict = field(default_factory=dict)        # final FieldResults
    pre_verify: dict = field(default_factory=dict)    # FieldResults before verification
    issues: list = field(default_factory=list)
    review: str = ""


def code_fingerprint() -> str:
    h = hashlib.sha256()
    for p in sorted((ROOT / "src/docintel").rglob("*.py")):
        h.update(p.read_bytes())
    return h.hexdigest()[:12]


class Harness:
    def __init__(self, C, workers: int = 2):
        self.C = C
        s5 = json.loads((ROOT / "reports/step5_prompts.json").read_text())
        gold_rows = {(r["title"], r["field"]): r for r in map(json.loads, (ROOT / "data/processed/gold_values.jsonl").read_text().splitlines())}
        self.examples = build_examples(C, gold_rows, s5["example_pool"])      # dev-only example pool (Step 5)
        self.workers = workers
        self._llms: dict[str, Gemini] = {}
        self._clean: dict[str, object] = {}

    def llm(self, model: str) -> Gemini:
        if model not in self._llms:
            self._llms[model] = Gemini(CACHE, model)
        return self._llms[model]

    def cleaned(self, t):
        if t not in self._clean:
            self._clean[t] = clean(self.C[t].text)
        return self._clean[t]

    # ------------------------------------------------------------------------ run
    def run(self, cfg: Config, titles: list[str]) -> dict[str, DocResult]:
        llm = self.llm(cfg.model)
        ex = self.examples if "few_shot" in cfg.strategy else []
        base = instructions(cfg.strategy, ex)
        schema = response_schema(cfg.strategy)
        version = VERSION + (f"-{cfg.tag}" if cfg.tag else "")

        def one(t):
            c = self.C[t]
            t0 = time.perf_counter()
            cl = self.cleaned(t)
            ctx = context(cfg.context, cl.text)
            system = base + ("\n\n" + ctx if ctx else "")
            spans = [None] if cfg.chunking == "full" else chunk(cl.text, "section", 4000, 400)
            local = time.perf_counter() - t0
            raws, errs, it, ot, sec = [], [], 0, 0, 0.0
            for i, sp in enumerate(spans):
                if sp is None:
                    user = cl.text
                else:
                    head = f"Contract part {i + 1} of {len(spans)}.\n\n" if len(spans) > 1 else ""
                    user = head + cl.text[sp.start:sp.end]
                r = llm.generate(version, system, user, schema, meta={"config": cfg.name, "title": t, "part": i})
                raws.append(r.data)
                it += r.in_tok; ot += r.out_tok; sec += r.seconds
                if r.error:
                    errs.append(r.error)
            t1 = time.perf_counter()
            d = DocResult(t, raws, errs, it, ot, sec)
            d.struct_issues = sum(len(check_structure(x)) for x in raws)
            loc = Locator(c.text, cl)
            parts = [parse_answer(x or {}, resolve=not cfg.postprocess) for x in raws]
            if cfg.postprocess:
                fields, merged = process(parts, loc, "prefer_first")
                unloc = {k: m.unlocated_quotes for k, m in merged.items()}
            else:                                       # ablation: raw model quotes, first part only
                fields, unloc = None, {}
            d.pre_verify = fields
            if fields is not None:
                v = verify(fields, c.text, unloc, mode=cfg.verify_mode)
                d.issues = v.issues + check_injection(c.text)
                d.fields = v.fields if cfg.verify else fields
                d.review = "needs_review" if review_flags(d.fields, d.issues if cfg.verify else []) else "accepted"
            d.local_seconds = local + time.perf_counter() - t1
            d._parts = parts                            # for the no-postprocess ablation
            return d

        workers = min(self.workers, self.llm(cfg.model).settings.get("workers", self.workers))
        with ThreadPoolExecutor(workers) as pool:
            return {d.title: d for d in pool.map(one, titles)}

    # ------------------------------------------------------------------------ measure
    def measure(self, cfg: Config, res: dict[str, DocResult]) -> tuple[dict, dict]:
        C = self.C
        complete = [t for t, d in res.items() if not d.errors]
        if cfg.postprocess:
            parsed = {t: from_field_results(res[t].fields) for t in complete}
        else:
            parsed = {t: res[t]._parts[0] for t in complete if len(res[t]._parts) == 1}
        summary, per_doc = score_docs(C, parsed)
        n = len(res)
        found_vals = unsupported = 0
        for t in complete:
            d = res[t]
            if d.pre_verify is None:
                continue
            for k in SCORED_VALUES:
                if d.pre_verify[k].status is Status.FOUND:
                    found_vals += 1
            unsupported += sum(i.code == "unsupported_value" for i in d.issues)
        not_proc = sum(fr.status is Status.NOT_PROCESSED for t in complete if res[t].fields for fr in res[t].fields.values())
        calls = sum(len(d.raw) for d in res.values())
        m = {
            "config": asdict(cfg), "n_docs": n, "complete_docs": len(complete),
            "failed_calls": sum(len(d.errors) for d in res.values()), "calls": calls,
            "span": summary["span"], "value": summary["value"], "presence_accuracy": summary["presence_accuracy"],
            "span_f1_by_field": summary["span_f1_by_field"], "value_f1_by_field": summary["value_f1_by_field"],
            "schema_compliance": round(sum(1 for d in res.values() for x in d.raw if x is not None and not check_structure(x)) / max(1, calls), 4),
            "valid_json": round(sum(x is not None for d in res.values() for x in d.raw) / max(1, calls), 4),
            "hallucination_rate_before_verify": round(unsupported / found_vals, 4) if found_vals else None,
            "quotes_not_in_document": sum(i.code == "quote_not_in_document" for d in res.values() for i in d.issues),
            "rejection_rate": round(sum(d.review == "needs_review" for d in res.values()) / n, 4) if cfg.postprocess else None,
            "not_processed_field_rate": round(not_proc / max(1, len(complete) * len(FIELDS)), 4),
            "input_tokens_per_doc": round(sum(d.in_tok for d in res.values()) / n),
            "output_tokens_per_doc": round(sum(d.out_tok for d in res.values()) / n),
            "llm_seconds_per_doc": round(sum(d.llm_seconds for d in res.values()) / n, 2),
            "local_seconds_per_doc": round(sum(d.local_seconds for d in res.values()) / n, 3),
        }
        return m, per_doc

    def log(self, m: dict, split: str, titles: list[str]) -> None:
        rec = {"time": dt.datetime.now().isoformat(timespec="seconds"), "split": split,
               "titles_sha": hashlib.sha256("\n".join(sorted(titles)).encode()).hexdigest()[:12],
               "code": code_fingerprint(), "prompt_version": VERSION, **m}
        path = ROOT / "reports/experiments.jsonl"
        ident = (rec["code"], json.dumps(rec["config"], sort_keys=True), rec["titles_sha"])
        if path.exists():                               # same code + config + contracts = same result: log once
            for line in path.read_text().splitlines():
                o = json.loads(line)
                if (o["code"], json.dumps(o["config"], sort_keys=True), o["titles_sha"]) == ident:
                    return
        with path.open("a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def extraction(self, cfg: Config, d: DocResult):
        """Full schema object (used to check that every final output validates)."""
        c = self.C[d.title]
        run = RunInfo(pipeline_version=code_fingerprint(), model=cfg.model, prompt_version=VERSION,
                      context_config=cfg.context, created_at=dt.datetime(2026, 12, 18))
        return build_extraction(d.fields, d.issues if cfg.verify else [], document_id=d.title[:60],
                                source_filename=c.pdf_path.name, source_bytes=c.pdf_path.read_bytes(),
                                text=c.text, text_source="cuad_txt", run=run)
