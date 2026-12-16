"""Recompute the manuscript's main table from scene scores and held-out totals."""
from collections import defaultdict
import csv
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
DOMAINS = ("interior", "bridge", "tunnel", "facade", "heritage")
AGENTS = ("Cloud2BIM", "Sol", "Opus", "Kimi", "Terra", "Qwen", "TerraTeam")


def read(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def totals():
    domain = {row["scene"]: row["domain"] for row in read(HERE.parent / "benchmark/scenes.csv")}
    groups = defaultdict(list)
    for row in read(HERE / "public_scores.csv"):
        value = row["surface_f1"]
        counts = (1, float(row["r5"]), float(row["miou"]), float(value or 0), int(bool(value)),
                  int(row["engineering_pass"]))
        agent = row["agent"]
        groups[agent, domain[row["scene"]]].append(counts)
        if agent != "Cloud2BIM":
            groups[agent, "all"].append(counts)
    for row in read(HERE / "heldout_totals.csv"):
        counts = (int(row["scenes"]), float(row["r5_sum"]), float(row["miou_sum"]),
                  float(row["surface_f1_sum"]), int(row["surface_f1_count"]), int(row["engineering_passes"]))
        for group in ("all", "bridge"):
            groups[row["agent"], group].append(counts)
    return {k: tuple(map(sum, zip(*parts))) for k, parts in groups.items()}


def main():
    results = totals()
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(["method", "all_R5", "all_mIoU", "all_surface_F1", "all_ECR"] +
                    [f"{domain}_{metric}" for domain in DOMAINS for metric in ("R5", "mIoU", "ECR")])
    for agent in AGENTS:
        cells = []
        for group in ("all", *DOMAINS):
            if (agent, group) not in results:
                cells.extend([""] * (4 if group == "all" else 3))
                continue
            n, r5, miou, f1, measured, passed = results[agent, group]
            values = [r5 / n, miou / n]
            if group == "all":
                values.append(f1 / measured)
            values.append(passed / n)
            cells.extend(f"{100 * v:.1f}" for v in values)
        writer.writerow([agent, *cells])


if __name__ == "__main__":
    main()
