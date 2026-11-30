import json
import os
import re
from openai import OpenAI

DEFAULT_MODEL = "gpt-4o-2024-08-06"
MAX_MUTANTS_PER_PROMPT = 5 # menghindari konteks panjang serta dibatasi berdasarkan arahan penelitian
_TOKEN_ACCUMULATOR = 0
_CALL_ACCUMULATOR = 0
FENCE = "`" * 3


def _get_client() -> OpenAI:
  api_key = os.environ.get("OPENAI_API_KEY")
  if not api_key:
    raise EnvironmentError(
        "OPENAI_API_KEY belum diatur. Jalankan: export"
        ' OPENAI_API_KEY= [API Key Anda] atau setel di file .env.'
    )
  return OpenAI(api_key=api_key)


def reset_llm_counters() -> None:
  global _TOKEN_ACCUMULATOR, _CALL_ACCUMULATOR
  _TOKEN_ACCUMULATOR = 0
  _CALL_ACCUMULATOR = 0


def consume_llm_counters() -> tuple[int, int]:
  """Mengembalikan (total_tokens, total_calls) lalu mereset kedua penghitung."""
  global _TOKEN_ACCUMULATOR, _CALL_ACCUMULATOR
  tokens, calls = _TOKEN_ACCUMULATOR, _CALL_ACCUMULATOR
  _TOKEN_ACCUMULATOR = 0
  _CALL_ACCUMULATOR = 0
  return tokens, calls


def reset_token_counter() -> None:
  reset_llm_counters()


def consume_token_counter() -> int:
  tokens, _ = consume_llm_counters()
  return tokens


def _log_token_usage(stage: str, response) -> None:
  global _TOKEN_ACCUMULATOR, _CALL_ACCUMULATOR
  _CALL_ACCUMULATOR += 1
  if response.usage:
    _TOKEN_ACCUMULATOR += response.usage.total_tokens
    print(
        f"[Token - {stage}] "
        f"Input: {response.usage.prompt_tokens} | "
        f"Output: {response.usage.completion_tokens} | "
        f"Total: {response.usage.total_tokens}"
    )


def strip_java_comments(source_code: str) -> str:
  """Menghapus komentar Java sambil mempertahankan jumlah baris agar nomor baris PIT akurat."""
  pattern = (
      r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|//[^\n]*|/\*[\s\S]*?\*/'
  )

  def _replacer(match: re.Match) -> str:
    text = match.group(0)
    if text.startswith('"') or text.startswith("'"):
      return text
    return "\n" * text.count("\n")

  return re.sub(pattern, _replacer, source_code)


def extract_java_code(response_text: str) -> str:
  match = re.search(r"```(?:java)?\s*(.*?)```", response_text, re.DOTALL)
  if match:
    return match.group(1).strip()
  return response_text.strip()


def _number_lines(code: str, start_line: int = 1) -> str:
  return "\n".join(
      f"L{idx}: {line}"
      for idx, line in enumerate(code.splitlines(), start=start_line)
  )


def extract_method_context(
    source_code: str,
    class_name: str,
    method_name: str | None,
    target_lines: list[int],
) -> str:
  """Mengekstrak header kelas + body method target dengan nomor baris asli.

  Jika batas method tidak dapat diisolasi secara pasti, fallback ke seluruh kelas bernomor.
  """
  clean_code = strip_java_comments(source_code)
  lines = clean_code.splitlines()
  if not method_name or not target_lines:
    return _number_lines(clean_code)

  simple_cls = class_name.split(".")[-1]
  search_name = simple_cls if method_name == "<init>" else method_name

  # Lacak kedalaman kurung kurawal per baris
  depths: list[int] = []
  depth = 0
  for ln in lines:
    depths.append(depth)
    depth += ln.count("{") - ln.count("}")

  min_t = max(1, min(target_lines))
  max_t = min(len(lines), max(target_lines))

  # Cari baris awal method target di atas min_t (pada kedalaman kelas = 1)
  start_idx: int | None = None
  for idx in range(min_t - 1, -1, -1):
    if depths[idx] == 1 and re.search(
        rf"\b{re.escape(search_name)}\s*\(", lines[idx]
    ):
      start_idx = idx
      break

  if start_idx is None:
    return _number_lines(clean_code)

  # Cari baris penutup method saat kedalaman kembali ke 1
  end_idx = start_idx
  entered = False
  cur_depth = depths[start_idx]
  for idx in range(start_idx, len(lines)):
    cur_depth += lines[idx].count("{") - lines[idx].count("}")
    if "{" in lines[idx]:
      entered = True
    end_idx = idx
    if entered and cur_depth <= 1:
      break

  if end_idx + 1 < max_t:
    return _number_lines(clean_code)

  # Kumpulkan header (package, import, deklarasi kelas & field pada kedalaman <= 1)
  header_lines: list[str] = []
  for idx, ln in enumerate(lines):
    if idx >= start_idx:
      break
    if depths[idx] == 0 or (
        depths[idx] == 1 and "{" not in ln and not ln.strip().endswith(")")
    ):
      if ln.strip():
        header_lines.append(f"L{idx + 1}: {ln}")

  method_block = [
      f"L{idx + 1}: {lines[idx]}" for idx in range(start_idx, end_idx + 1)
  ]
  return "\n".join(header_lines + ["// ... target method ..."] + method_block)


def format_mutation_feedback(
    mutants: list[dict],
    source_code: str,
) -> str:
  if not mutants:
    return "No target mutants provided."

  source_lines = strip_java_comments(source_code).splitlines()
  entries = []
  for idx, m in enumerate(mutants, start=1):
    line_num = int(m.get("line_number", 0))
    code_line = ""
    if 1 <= line_num <= len(source_lines):
      code_line = source_lines[line_num - 1].strip()

    operator_short = m.get("mutator", "").split(".")[-1]
    entry = (
        f"{idx}. Line {line_num} | Method: `{m.get('mutated_method', '')}` | "
        f"Status: `{m.get('status', 'SURVIVED')}` | "
        f"Operator: `{operator_short}` | "
        f"Mutation: {m.get('description', '')}"
    )
    if code_line:
      entry += f"\n   Original statement (L{line_num}): `{code_line}`"
    entries.append(entry)

  return "\n".join(entries)


def judge_equivalent_mutants(
    class_name: str,
    source_code: str,
    survived_mutants: list[dict],
    model: str = DEFAULT_MODEL,
) -> set[str]:
  """Menyaring survived mutant ekuivalen per batch berdasarkan konstanta MAX_MUTANTS_PER_PROMPT.

  Returns:
    Himpunan mutant ID yang dinilai ekuivalen (tidak dikirim ke generator, tetap dihitung).
  """
  if not survived_mutants:
    return set()

  client = _get_client()
  equiv_ids: set[str] = set()

  for i in range(0, len(survived_mutants), MAX_MUTANTS_PER_PROMPT):
    batch = survived_mutants[i : i + MAX_MUTANTS_PER_PROMPT]
    methods = {m.get("mutated_method", "") for m in batch}
    method_name = next(iter(methods)) if len(methods) == 1 else None
    target_lines = [int(m.get("line_number", 0)) for m in batch]
    context_code = extract_method_context(
        source_code, class_name, method_name, target_lines
    )
    feedback = format_mutation_feedback(batch, source_code)

    prompt = (
        f"# Equivalent Mutant Analysis for `{class_name}`\n"
        "Determine whether each surviving mutant below is semantically "
        "EQUIVALENT to the original program for ALL possible inputs.\n"
        "Be conservative: mark a mutant as equivalent ONLY if no valid input "
        "can ever cause an observable behavioral difference.\n\n"
        f"## Source Context (with line numbers):\n{FENCE}java\n{context_code}\n{FENCE}\n\n"
        f"## Candidate Surviving Mutants:\n{feedback}\n\n"
        'Return ONLY a JSON object in the exact format: {"equivalent_indices": [1, ...]} '
        "(use an empty list [] if none are equivalent)."
    )

    response = client.chat.completions.create(
        model=model,
        temperature=0.0,
        messages=[
            {
                "role": "system",
                "content": (
                    "You are an expert Java program analysis researcher. "
                    "Output strictly valid JSON only."
                ),
            },
            {"role": "user", "content": prompt},
        ],
    )
    _log_token_usage("EquivJudge", response)
    raw = (response.choices[0].message.content or "").strip()
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if match:
      try:
        parsed = json.loads(match.group(0))
        for idx in parsed.get("equivalent_indices", []):
          if isinstance(idx, int) and 1 <= idx <= len(batch):
            equiv_ids.add(batch[idx - 1]["id"])
      except json.JSONDecodeError:
        pass

  return equiv_ids


def generate_mutation_guided_test(
    class_name: str,
    source_code: str,
    existing_tests: str,
    target_mutants: list[dict],
    test_class_name: str | None = None,
    method_name: str | None = None,
    model: str = DEFAULT_MODEL,
    temperature: float = 0.0,
) -> str:
  """Membangkitkan kelas JUnit 4 per method dengan maks {MAX_MUTANTS_PER_PROMPT} mutant per prompt (stateless)."""
  client = _get_client()
  batch = target_mutants[:MAX_MUTANTS_PER_PROMPT]
  target_lines = [int(m.get("line_number", 0)) for m in batch]
  method_context = extract_method_context(
      source_code, class_name, method_name, target_lines
  )
  feedback_block = format_mutation_feedback(batch, source_code)

  simple_name = class_name.split(".")[-1]
  target_test_cls = test_class_name or f"{simple_name}_LLMTest"

  # Batasi potongan existing tests agar konteks tetap ringkas namun memberi contoh pemakaian CUT
  existing_snippet = existing_tests[:4000]

  system_prompt = (
      "You are an expert Java software testing engineer specializing in "
      "mutation-guided unit test generation using JUnit 4. Always output a "
      "single complete, compilable Java test class wrapped in ```java ... ```."
  )

  user_prompt = f"""# Mutation-Guided Unit Test Generation for `{class_name}`
## Target Method Context (with original line numbers):
{FENCE}java
{method_context}
{FENCE}

## Existing Tests (CUT usage examples — do NOT duplicate):
{FENCE}java
{existing_snippet}
{FENCE}

## Target Mutants to Kill (max {MAX_MUTANTS_PER_PROMPT}):
{feedback_block}

## Task & Rules:
Generate a NEW JUnit 4 test class named `{target_test_cls}` in the same package as `{class_name}` containing ONLY new `@Test` methods specifically designed to kill the target mutants above on the ORIGINAL code.
- Use strictly **JUnit 4** (`org.junit.Test`, `org.junit.Assert.*`).
- Do NOT use `@Before` or `@After`.
- Make each `@Test` method atomic, deterministic, and independent (must pass identically across repeated runs).
- Ensure expected values strictly match the behavior of the ORIGINAL source code above.
- Output ONLY the complete Java code for `{target_test_cls}` inside {FENCE}java ... {FENCE} blocks."""

  response = client.chat.completions.create(
      model=model,
      temperature=temperature,
      messages=[
          {"role": "system", "content": system_prompt},
          {"role": "user", "content": user_prompt},
      ],
  )
  _log_token_usage("Generate", response)
  return extract_java_code(response.choices[0].message.content or "")


def _classify_maven_error(error_log: str) -> str:
  if "COMPILATION ERROR" in error_log or "cannot find symbol" in error_log:
    return "COMPILATION"
  return "ASSERTION_OR_RUNTIME"


def repair_failed_test(
    class_name: str,
    source_code: str,
    failed_test_code: str,
    error_log: str,
    method_name: str | None = None,
    target_lines: list[int] | None = None,
    model: str = DEFAULT_MODEL,
) -> str:
  """Memperbaiki kandidat test yang gagal kompilasi atau eksekusi (stateless, temperature=0)."""
  client = _get_client()
  context_code = (
      extract_method_context(
          source_code, class_name, method_name, target_lines or []
      )
      if method_name and target_lines
      else _number_lines(strip_java_comments(source_code))
  )
  error_type = _classify_maven_error(error_log)

  if error_type == "COMPILATION":
    repair_directive = (
        "This is a **Compilation/Syntax Error**. Fix missing imports, wrong"
        " package/class names, type mismatches, or syntax issues without"
        " removing the test assertions."
    )
  else:
    repair_directive = (
        "This is an **Assertion/Runtime Error** against the original program."
        " Trace the original source code carefully and adjust expected oracle"
        " values or inputs so every `@Test` passes deterministically on the"
        " original program while preserving strong assertions."
    )

  prompt = (
      f"# JUnit 4 Test Repair ({error_type})\n"
      f"{repair_directive}\n\n"
      f"## Original Source Context (`{class_name}`):\n"
      f"{FENCE}java\n{context_code}\n{FENCE}\n\n"
      f"## Failing Test Class:\n"
      f"{FENCE}java\n{failed_test_code}\n{FENCE}\n\n"
      f"## Maven Compiler / Surefire Error Log:\n"
      f"{FENCE}text\n{error_log}\n{FENCE}\n\n"
      f"Output ONLY the complete fixed Java test class inside {FENCE}java ..."
      f" {FENCE} blocks."
  )

  response = client.chat.completions.create(
      model=model,
      temperature=0.0,
      messages=[
          {
              "role": "system",
              "content": (
                  "You are an expert Java engineer repairing JUnit 4 unit"
                  f" tests. Output only compilable Java code inside {FENCE}java"
                  f" ... {FENCE}."
              ),
          },
          {"role": "user", "content": prompt},
      ],
  )
  _log_token_usage(f"Repair-{error_type}", response)
  return extract_java_code(response.choices[0].message.content or "")