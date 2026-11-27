import csv
import glob
import os
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

CSV_COLUMNS = [
    "timestamp",
    "put_name",
    "commit_hash",
    "cut",
    "iteration",
    "line_coverage_pct",
    "branch_coverage_pct",
    "mutation_score_pct",
    "killed",
    "uncovered",
    "survived",
    "total_mutants",
    "llm_tokens",
    "elapsed_sec",
    "notes",
]


def parse_jacoco_metrics(
    project_dir: str, target_class: str
) -> tuple[float, float]:
  """Membaca target/site/jacoco/jacoco.xml dan mengembalikan (line_cov_pct, branch_cov_pct)."""
  jacoco_path = os.path.join(project_dir, "target", "site", "jacoco", "jacoco.xml")
  if not os.path.exists(jacoco_path):
    return 0.0, 0.0

  tree = ET.parse(jacoco_path)
  root = tree.getroot()
  target_internal_name = target_class.replace(".", "/")

  for cls_elem in root.findall(".//class"):
    if cls_elem.attrib.get("name") == target_internal_name:
      line_cov = 0.0
      branch_cov = 0.0
      for counter in cls_elem.findall("counter"):
        ctype = counter.attrib.get("type")
        covered = int(counter.attrib.get("covered", "0"))
        missed = int(counter.attrib.get("missed", "0"))
        total = covered + missed
        if total > 0:
          pct = (covered / total) * 100.0
          if ctype == "LINE":
            line_cov = round(pct, 2)
          elif ctype == "BRANCH":
            branch_cov = round(pct, 2)
      return line_cov, branch_cov

  return 0.0, 0.0


def parse_pitest_metrics(
    mutations_xml_path: str | None, target_class: str
) -> dict[str, int | float]:
  """Membaca mutations.xml dari PITest dan mengembalikan metrik mutasi untuk CUT."""
  if not mutations_xml_path or not os.path.exists(mutations_xml_path):
    return {
        "mutation_score_pct": 0.0,
        "killed": 0,
        "uncovered": 0,
        "survived": 0,
        "total_mutants": 0,
    }

  tree = ET.parse(mutations_xml_path)
  root = tree.getroot()

  killed = 0
  uncovered = 0
  survived = 0
  total = 0

  for mut in root.findall("mutation"):
    mutated_cls = (mut.findtext("mutatedClass") or "").strip()
    if mutated_cls != target_class:
      continue
    total += 1
    status = (mut.attrib.get("status") or "").strip().upper()
    if status == "KILLED":
      killed += 1
    elif status == "NO_COVERAGE":
      uncovered += 1
    elif status == "SURVIVED":
      survived += 1

  ms = round((killed / total) * 100.0, 2) if total > 0 else 0.0
  return {
      "mutation_score_pct": ms,
      "killed": killed,
      "uncovered": uncovered,
      "survived": survived,
      "total_mutants": total,
  }


def find_latest_jacoco_or_pit_xml(
    project_dir: str, pattern: str
) -> str | None:
  matches = glob.glob(
      os.path.join(project_dir, "target", "pit-reports", "**", pattern),
      recursive=True,
  )
  if not matches:
    return None
  matches.sort(key=lambda p: os.path.getmtime(p), reverse=True)
  return matches[0]


def append_experiment_row(
    csv_path: str,
    put_name: str,
    commit_hash: str,
    cut: str,
    iteration: int,
    project_dir: str,
    mutations_xml_path: str | None,
    llm_tokens: int = 0,
    elapsed_sec: float = 0.0,
    notes: str = "",
) -> None:
  """Menambahkan satu baris hasil evaluasi ke berkas CSV."""
  os.makedirs(os.path.dirname(os.path.abspath(csv_path)), exist_ok=True)
  line_cov, branch_cov = parse_jacoco_metrics(project_dir, cut)
  pit = parse_pitest_metrics(mutations_xml_path, cut)

  file_exists = os.path.exists(csv_path) and os.path.getsize(csv_path) > 0
  row = {
      "timestamp": datetime.now(timezone.utc).isoformat(),
      "put_name": put_name,
      "commit_hash": commit_hash,
      "cut": cut,
      "iteration": iteration,
      "line_coverage_pct": line_cov,
      "branch_coverage_pct": branch_cov,
      "mutation_score_pct": pit["mutation_score_pct"],
      "killed": pit["killed"],
      "uncovered": pit["uncovered"],
      "survived": pit["survived"],
      "total_mutants": pit["total_mutants"],
      "llm_tokens": llm_tokens,
      "elapsed_sec": round(elapsed_sec, 3),
      "notes": notes,
  }

  with open(csv_path, "a", newline="", encoding="utf-8") as f:
    writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
    if not file_exists:
      writer.writeheader()
    writer.writerow(row)