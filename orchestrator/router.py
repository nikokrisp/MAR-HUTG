import glob
import os
import xml.etree.ElementTree as ET

# Pemetaan status PIT sesuai Subbab C:
# killed = {KILLED, TIMED_OUT, MEMORY_ERROR, RUN_ERROR}, NON_VIABLE dikeluarkan.
KILLED_STATUSES = {"KILLED", "TIMED_OUT", "MEMORY_ERROR", "RUN_ERROR"}
EXCLUDED_STATUSES = {"NON_VIABLE"}


def find_latest_mutations_xml(project_dir: str) -> str:
  pattern = os.path.join(
      project_dir, "target", "pit-reports", "**", "mutations.xml"
  )
  files = glob.glob(pattern, recursive=True)
  if not files:
    raise FileNotFoundError(
        "mutations.xml tidak ditemukan. Jalankan PITest terlebih dahulu."
    )
  return max(files, key=os.path.getmtime)


def make_mutant_id(record: dict) -> str:
  """Membuat pengenal stabil per mutant untuk pelacakan kill rate dan cache ekuivalensi."""
  return (
      f"{record['mutated_class']}::{record['mutated_method']}"
      f"{record['method_desc']}:{record['line_number']}:"
      f"{record['mutator']}:{record['description']}"
  )


def parse_and_route_mutants(
    xml_path: str, target_class: str | None = None
) -> dict[str, list[dict]]:
  tree = ET.parse(xml_path)
  root = tree.getroot()

  routed: dict[str, list[dict]] = {
      "KILLED": [],
      "UNCOVERED": [],
      "SURVIVED": [],
      "EXCLUDED": [],
  }

  for m in root.findall("mutation"):
    mutated_class = (m.findtext("mutatedClass", default="") or "").strip()
    if target_class and mutated_class != target_class:
      continue

    status = (m.attrib.get("status", "") or "").strip().upper()
    record = {
        "status": status,
        "mutated_class": mutated_class,
        "mutated_method": (m.findtext("mutatedMethod", default="") or "").strip(),
        "method_desc": (m.findtext("methodDescription", default="") or "").strip(),
        "line_number": int(m.findtext("lineNumber", default="0") or "0"),
        "mutator": (m.findtext("mutator", default="") or "").strip(),
        "description": (m.findtext("description", default="") or "").strip(),
    }
    record["id"] = make_mutant_id(record)

    if status in EXCLUDED_STATUSES:
      routed["EXCLUDED"].append(record)
    elif status in KILLED_STATUSES:
      routed["KILLED"].append(record)
    elif status == "NO_COVERAGE":
      routed["UNCOVERED"].append(record)
    elif status == "SURVIVED":
      routed["SURVIVED"].append(record)
    else:
      # Status selain yang di atas (mis. NOT_STARTED) dianggap tidak tercakup
      routed["UNCOVERED"].append(record)

  return routed


def group_mutants_by_method(mutants: list[dict]) -> dict[str, list[dict]]:
  """Mengelompokkan daftar mutant berdasarkan nama method target."""
  grouped: dict[str, list[dict]] = {}
  for m in mutants:
    method = m.get("mutated_method", "") or "<unknown>"
    grouped.setdefault(method, []).append(m)
  return grouped