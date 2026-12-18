"""Pair by generation seed, never by row position. Missing annotations stay missing."""
from __future__ import annotations

import csv
import json
import math
import re
from pathlib import Path
from itertools import combinations
from statistics import fmean, median

from .store import Invalid, require

RATINGS = {
    "follows_plot_0_1": "Причинная связь с предыдущими квестами",
    "consistent_0_1": "Согласованность с миром и хронологией",
    "uses_past_0_1": "Влияние более ранней истории на сюжет",
    "justified_effects_0_1": "Обоснованные изменения мира",
    "actionable_0_1": "Понятное действие игрока",
}
CORE = [k for k in RATINGS if k != "uses_past_0_1"]
LPI = ["active_npcs", "goals", "t1", "t2", "t3", "mysteries"]
PCV = ["immediacy", "gravity", "linkage", "divergence"]
REVIEW_FIELDS = [*RATINGS, *LPI, *PCV, "invented", "reused", "npc_tags", "hook_tags", "notes"]
RATES = {"first_valid": "Валидность с первой попытки", "valid": "Итоговая валидность",
         "usable": "Пригодные продолжения среди всех запросов", **RATINGS}
INDICES = {"lpi": "LPI · потенциал продолжения", "pcv": "PCV · конфликт одного события",
           "ea": "Eₐ · доля новых персонажей и зацепок"}


def _read(path, required):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, delimiter=";")
        header = reader.fieldnames or []
        require(len(header) == len(set(header)) and set(required) <= set(header),
                f"Проверь заголовок {path.name}. Обязательны {', '.join(required)}.")
        for row in reader:
            require(None not in row, f"{path.name}, строка {reader.line_num}. Лишнее поле.")
            if not any((v or "").strip() for v in row.values()):
                continue
            row["id"] = (row["id"] or "").strip()
            require(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", row["id"]),
                    f"{path.name}, строка {reader.line_num}. Ошибка в id.")
            yield row


def _integer(row, key, low=0, high=None, optional=False):
    value = (row.get(key) or "").strip()
    if not value and optional:
        return None
    try:
        number = int(value)
    except ValueError:
        raise Invalid(f"{row['id']} · {key}. Требуется целое число.") from None
    require((low is None or number >= low) and (high is None or number <= high),
            f"{row['id']} · {key}. Значение {number} вне допустимого диапазона.")
    return number


def _indices(row):
    # Peña et al., §§3.3, 3.5 and 4.4. One quest event, no campaign thresholds.
    counts = [_integer(row, k, optional=True) for k in LPI]
    ratings = [_integer(row, k, 1, 10, optional=True) for k in PCV]
    invented, reused = (_integer(row, k, optional=True) for k in ("invented", "reused"))
    lpi = pcv = ea = None
    if None not in counts:
        npcs, goals, t1, t2, t3, gaps = counts
        hooks = t1 + t2 + t3
        weighted = min(5, t1 + 0.6 * t2 + 0.2 * t3)
        rtn = 0.7 * min(npcs, 3) / 3 + 0.3 * weighted / 5
        mv = min(goals, 4) / 4
        ucr = t1 / hooks if hooks else 0
        th = gaps / 3 if gaps <= 3 else max(0, 1 - 0.15 * (gaps - 3))
        lpi = 0.4 * rtn + 0.3 * mv + 0.2 * ucr + 0.1 * th
    if None not in ratings:
        immediacy, gravity, linkage, divergence = ratings
        pcv = 4 * (immediacy + gravity) + linkage + divergence
    if None not in (invented, reused) and invented + reused:
        ea = invented / (invented + reused)
    return dict(lpi=lpi, pcv=pcv, ea=ea)


def _cases(directory):
    required = ["id", "seed", "history", "valid", "first_valid", "calls", "seconds"]
    cases, keys = {}, set()
    for row in _read(directory / "metrics.csv", required):
        token = row["id"]
        case = dict(id=token, seed=_integer(row, "seed", None))
        for key in ("history", "valid", "first_valid"):
            case[key] = _integer(row, key, 0, 1)
        pair = case["seed"], case["history"]
        require(token not in cases and pair not in keys, f"{token}. Повтор ID или пары seed и history.")
        require(case["first_valid"] <= case["valid"], f"{token}. Противоречивые признаки валидности.")
        keys.add(pair)
        try:
            seconds = float((row["seconds"] or "").replace(",", "."))
        except ValueError:
            raise Invalid(f"{token}. Проверь seconds.") from None
        require(math.isfinite(seconds) and seconds >= 0, f"{token}. Проверь seconds.")
        case.update(seconds=seconds, calls=_integer(row, "calls", 1))
        for key in ("input_tokens", "output_tokens"):
            case[key] = _integer(row, key, optional=True)
        cases[token] = case
    require(cases, "В metrics.csv нет результатов.")
    blind = directory / "blind.csv"
    reviews = {}
    if blind.exists():
        for row in _read(blind, ["id"]):
            token = row["id"]
            require(token in cases and cases[token]["valid"], f"{token}. Нет валидного ответа для оценки.")
            require(token not in reviews, f"{token}. Повтор оценки в blind.csv.")
            reviews[token] = row
    for token, case in cases.items():
        row = reviews.get(token, {})
        flags = {k: _integer(row, k, 0, 1, optional=True) for k in RATINGS}
        complete = all(flags[k] is not None for k in CORE)
        # Structural failures are unsuccessful requests, never zero ratings of prose.
        usable = 0 if not case["valid"] else int(all(flags[k] for k in CORE)) if complete else None
        case.update(reviewed=int(complete), usable=usable, **flags, **_indices(row))
    return list(cases.values())


def _ratio(yes, n):
    return {"yes": yes, "n": n, "rate": yes / n if n else None}


def diversity(directory):
    """Quest adaptation of Peña et al. eq. 13. Compare variants on the same input."""
    data = {0: [], 1: []}
    path = directory / "blind.csv"
    if path.exists():
        modes = {r["id"]: int(r["history"]) for r in _read(directory / "metrics.csv", ["id", "history"])}
        for r in _read(path, ["id"]):
            labels = [(r.get(k) or "").strip().casefold() for k in ("npc_tags", "hook_tags")]
            if not all(labels):
                continue
            data[modes[r["id"]]].append(tuple(
                {tag.strip() for tag in raw.split("|") if tag.strip() and tag.strip() != "-"}
                for raw in labels))

    def jaccard(a, b):
        return len(a & b) / len(a | b) if a or b else 1.0

    for mode in data:
        pairs = [1 - (jaccard(n1, n2) + jaccard(h1, h2)) / 2
                 for (n1, h1), (n2, h2) in combinations(data[mode], 2)]
        yield dict(mean=fmean(pairs) if pairs else None, n=len(data[mode]), pairs=len(pairs))


def _group(rows):
    def values(k):
        return [r[k] for r in rows if r[k] is not None]

    n = len(rows)
    coverage = _ratio(sum(values("reviewed")), sum(values("valid")))
    rates = {}
    for k in RATES:
        vals = values(k)
        if k == "usable" and len(vals) < n:
            rates[k] = {"yes": None, "n": n, "rate": None}
        else:
            rates[k] = _ratio(sum(vals), len(vals))
    means = {}
    for k in INDICES:
        vals = values(k)
        means[k] = {"mean": fmean(vals) if vals else None, "n": len(vals)}
    return {"n": n, "coverage": coverage, "rates": rates, "indices": means,
            "median_seconds": median(values("seconds")) if rows else None,
            "calls": sum(values("calls")),
            **{k: sum(values(k)) if n and len(values(k)) == n else None
               for k in ("input_tokens", "output_tokens")}}


def _paired(cases):
    by_seed = {}
    for case in cases:
        by_seed.setdefault(case["seed"], {})[case["history"]] = case
    pairs = [(r[0], r[1]) for r in by_seed.values() if len(r) == 2]
    result = {"n": len(pairs), "unpaired": len(by_seed) - len(pairs), "rates": {}}
    for k in RATES:
        diffs = [b[k] - a[k] for a, b in pairs if None not in (a[k], b[k])]
        if k == "usable" and any(case["usable"] is None for case in cases):
            diffs = []
        result["rates"][k] = {"n": len(diffs), "wins": diffs.count(1), "losses": diffs.count(-1),
                              "ties": diffs.count(0), "delta_pp": 100 * sum(diffs) / len(diffs) if diffs else None}
    return result


def _markdown(report):
    a, b, pairs = (report[k] for k in ("without_history", "with_history", "paired"))

    def ratio(item):
        return "—" if item["rate"] is None else f"{item['yes']}/{item['n']} ({item['rate']:.1%})"

    def mean(item):
        return "—" if not item["n"] else f"{item['mean']:.3f} (n={item['n']})"

    lines = ["# Влияние истории на продолжение квеста", "",
             f"Полных пар по seed — {pairs['n']}. Запросов без пары — {pairs['unpaired']}.",
             "", "| Показатель | Без истории | С историей | Разница в п. п. | Пар |",
             "|---|---:|---:|---:|---:|",
             f"| Полностью оценено валидных ответов | {ratio(a['coverage'])} | {ratio(b['coverage'])} | — | — |"]
    for k, label in RATES.items():
        p = pairs["rates"][k]
        delta = "—" if p["delta_pp"] is None else f"{p['delta_pp']:+.1f}"
        lines.append(f"| {label} | {ratio(a['rates'][k])} | {ratio(b['rates'][k])} | {delta} | {p['n']} |")
    lines += ["", "Разница равна доле с историей минус доля без истории на одних и тех же парах. "
              "У каждого критерия свой знаменатель. Прочерк означает отсутствие оценки.",
              "", "Пригодность требует формальной валидности, причинной связи, согласованности, "
              "обоснованных изменений и понятного действия. Невалидный ответ даёт ноль только в "
              "пригодности и формальной проверке. Для каждой группы итог готов после оценки всех "
              "её валидных ответов по четырём критериям. Если валидных ответов нет, качество текста неизвестно.",
              "", "## Затраты и дополнительные оценки", "",
              "| Показатель | Без истории | С историей |", "|---|---:|---:|"]
    for k, label in (("n", "Запросы"), ("calls", "Вызовы модели"),
                     ("median_seconds", "Медиана времени на запрос с повторами, с"),
                     ("input_tokens", "Входные токены за все попытки"),
                     ("output_tokens", "Выходные токены за все попытки")):
        vals = ["—" if r[k] is None else str(round(r[k], 3)) for r in (a, b)]
        lines.append(f"| {label} | {vals[0]} | {vals[1]} |")
    for k, label in INDICES.items():
        lines.append(f"| {label} | {mean(a['indices'][k])} | {mean(b['indices'][k])} |")
    def diversity_cell(group):
        div = group["diversity"]
        return "—" if not div["pairs"] else f"{div['mean']:.3f} ({div['pairs']} пар)"
    lines.append(f"| Divα · различие вариантов | {diversity_cell(a)} | {diversity_cell(b)} |")
    lines += ["", "Дополнительные показатели усреднены по размеченным квестам. "
              "Формулы [Peña и соавт.](https://www.mdpi.com/2076-3417/16/19/9966) "
              "адаптированы для одного квеста без порогов пригодности. В Eₐ учитываются только "
              "однозначно новые и повторно использованные персонажи и сюжетные зацепки. "
              "При нулевой сумме Eₐ не определена. Divα сравнивает пары ответов с разными seed в одном режиме.",
              "", "Разные seed одного мира показывают вариативность ответов на этом сценарии. "
              "Для вывода о других сюжетах нужны независимые миры.", ""]
    return "\n".join(lines)


def summarize(directory: Path) -> str:
    """Recompute all derived files without modifying metrics.csv or blind.csv."""
    directory = Path(directory)
    cases = _cases(directory)
    report = {"without_history": _group([c for c in cases if not c["history"]]),
              "with_history": _group([c for c in cases if c["history"]]),
              "paired": _paired(cases)}
    report["without_history"]["diversity"], report["with_history"]["diversity"] = diversity(directory)
    content = _markdown(report)
    with (directory / "review_scores.csv").open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=list(cases[0]), delimiter=";")
        writer.writeheader()
        writer.writerows(cases)
    (directory / "summary.json").write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")
    (directory / "summary.md").write_text(content, encoding="utf-8")
    return content
