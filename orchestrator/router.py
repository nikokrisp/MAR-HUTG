import glob
import os
import xml.etree.ElementTree as ET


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


def parse_and_route_mutants(
    xml_path: str, target_class: str | None = None
) -> dict:
  tree = ET.parse(xml_path)
  root = tree.getroot()

  routed = {
      "KILLED": [],
      "UNCOVERED": [],  # Target -> Kex (fallback -> LLM)
      "SURVIVED": [],  # Target -> GPT-4o dengan Mutation Feedback
      "OTHER": [],
  }

  for m in root.findall("mutation"):
    mutated_class = m.findtext("mutatedClass", default="")
    if target_class and mutated_class != target_class:
      continue

    status = m.attrib.get("status", "")
    record = {
        "status": status,
        "mutated_class": mutated_class,
        "mutated_method": m.findtext("mutatedMethod", default=""),
        "method_desc": m.findtext("methodDescription", default=""),
        "line_number": int(m.findtext("lineNumber", default="0")),
        "mutator": m.findtext("mutator", default=""),
        "description": m.findtext("description", default=""),
    }

    if status == "KILLED":
      routed["KILLED"].append(record)
    elif status == "NO_COVERAGE":
      routed["UNCOVERED"].append(record)
    elif status == "SURVIVED":
      routed["SURVIVED"].append(record)
    else:
      routed["OTHER"].append(record)

  return routed