import os
import re
from openai import OpenAI

DEFAULT_MODEL = "gpt-4o"
_TOKEN_ACCUMULATOR = 0


def _get_client() -> OpenAI:
  """Menginisialisasi klien OpenAI dengan validasi OPENAI_API_KEY."""
  api_key = os.environ.get("OPENAI_API_KEY")
  if not api_key:
    raise EnvironmentError(
        "OPENAI_API_KEY belum diatur. Jalankan: export"
        ' OPENAI_API_KEY="sk-proj-..."'
    )
  return OpenAI(api_key=api_key)


def reset_token_counter() -> None:
  global _TOKEN_ACCUMULATOR
  _TOKEN_ACCUMULATOR = 0


def consume_token_counter() -> int:
  global _TOKEN_ACCUMULATOR
  total = _TOKEN_ACCUMULATOR
  _TOKEN_ACCUMULATOR = 0
  return total


def _log_token_usage(stage: str, response) -> None:
  """Mencetak dan mengakumulasi jumlah token dari respons OpenAI."""
  global _TOKEN_ACCUMULATOR
  if response.usage:
    _TOKEN_ACCUMULATOR += response.usage.total_tokens
    print(
        f"[Token - {stage}] "
        f"Input: {response.usage.prompt_tokens} | "
        f"Output: {response.usage.completion_tokens} | "
        f"Total: {response.usage.total_tokens}"
    )
    

def strip_java_comments(source_code: str) -> str:
  """Menghapus komentar Java (// dan /* ... */) sambil mempertahankan jumlah baris

  agar nomor baris dari laporan PITest (mutations.xml) tetap akurat.
  """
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
  """Mengekstrak blok kode Java dari respons markdown LLM."""
  match = re.search(r"```(?:java)?\s*(.*?)```", response_text, re.DOTALL)
  if match:
    return match.group(1).strip()
  return response_text.strip()


def summarize_source_code(
    class_name: str,
    source_code: str,
    model: str = DEFAULT_MODEL,
) -> str:
  """Tahap preprocessing (code summarization) untuk merangkum tujuan kelas,

  format/batasan input, dan kondisi batas dari kode tanpa komentar.
  """
  client = _get_client()
  clean_code = strip_java_comments(source_code)

  prompt = (
      "Summarize the following Java class in 2-3 concise sentences for unit"
      " test generation. State its intended functionality, input constraints,"
      f" and boundary conditions (`{class_name}`). Do not output code.\n\n"
      f"```java\n{clean_code}\n```"
  )

  response = client.chat.completions.create(
      model=model,
      temperature=0.0,
      messages=[{"role": "user", "content": prompt}],
  )
  _log_token_usage("Summarize", response)
  return (response.choices[0].message.content or "").strip()


def format_mutation_feedback(
    survived_mutants: list[dict],
    source_code: str,
) -> str:
  """Memformat daftar mutant dari router.py disertai baris kode sumber yang dimutasi."""
  if not survived_mutants:
    return "No surviving mutants provided."

  source_lines = source_code.splitlines()
  entries = []

  for idx, m in enumerate(survived_mutants, start=1):
    line_num = int(m.get("line_number", 0))
    code_line = ""
    if 1 <= line_num <= len(source_lines):
      code_line = source_lines[line_num - 1].strip()

    operator_short = m.get("mutator", "").split(".")[-1]
    entry = (
        f"{idx}. Line {line_num} | Method: `{m.get('mutated_method', '')}` | "
        f"Status: `{m.get('status', 'SURVIVED')}` | "
        f"Operator: `{operator_short}` | "
        f"Description: {m.get('description', '')}"
    )
    if code_line:
      entry += f"\n   Mutated statement: `{code_line}`"
    entries.append(entry)

  return "\n".join(entries)


def generate_mutation_guided_test(
    class_name: str,
    source_code: str,
    existing_tests: str,
    survived_mutants: list[dict],
    test_class_name: str | None = None,
    code_summary: str | None = None,
    model: str = DEFAULT_MODEL,
    temperature: float = 0.0,
) -> str:
  """Menghasilkan kelas unit test JUnit 4 menggunakan struktur dialog multi-peran

  (system -> user [CUT + summary] -> assistant [existing tests] -> user [mutants]).
  """
  client = _get_client()
  clean_code = strip_java_comments(source_code)
  simple_name = class_name.split(".")[-1]
  target_test_cls = test_class_name or f"{simple_name}_LLMTest"

  summary_text = (
      code_summary.strip()
      if code_summary is not None
      else summarize_source_code(class_name, clean_code, model=model)
  )
  feedback_block = format_mutation_feedback(survived_mutants, clean_code)

  system_prompt = (
      "You are an expert Java software testing engineer specializing in "
      "mutation-guided unit test generation using JUnit 4. Always output a "
      "single complete, compilable Java test class wrapped in ```java ... ```."
  )

  initial_user_prompt = f"""# Unit Test Context for `{class_name}`
## Source Code Summary:
{summary_text}

## Class Under Test (`{class_name}`, without comments):
```java
{clean_code}
```"""

  mutation_followup_prompt = f"""The existing test suite above already covers parts of `{class_name}`, but failed to kill the following surviving mutants:

## Surviving Mutants (Mutation Feedback):
{feedback_block}

## Task & Rules:
Generate a NEW JUnit 4 test class named `{target_test_cls}` in the same package as `{class_name}` containing ONLY new `@Test` methods specifically designed to kill the surviving mutants above.
- All tests must strictly use **JUnit 4** (`org.junit.Test`, `org.junit.Assert.*`).
- Do NOT use `@Before` or `@After` test methods.
- Do NOT repeat tests that already exist in the previous test suite.
- Make each `@Test` method atomic, deterministic, and independent.
- In case of mocking, use Mockito, but do not mock simple data or pure logic unnecessarily.
- Name all test methods according to the template `[MethodUnderTest][Scenario]Test` using English letters only.
- Output ONLY the complete Java code for `{target_test_cls}` inside ```java ... ``` blocks."""

  response = client.chat.completions.create(
      model=model,
      temperature=temperature,
      messages=[
          {"role": "system", "content": system_prompt},
          {"role": "user", "content": initial_user_prompt},
          {"role": "assistant", "content": f"```java\n{existing_tests}\n```"},
          {"role": "user", "content": mutation_followup_prompt},
      ],
  )
  _log_token_usage("Generate", response)
  return extract_java_code(response.choices[0].message.content or "")


def _classify_maven_error(error_log: str) -> str:
  """Membedakan kesalahan kompilasi/sintaks dan kegagalan assertion/runtime."""
  if "COMPILATION ERROR" in error_log or "cannot find symbol" in error_log:
    return "COMPILATION"
  return "ASSERTION_OR_RUNTIME"


FENCE = "`" * 3


def repair_failed_test(
    class_name: str,
    source_code: str,
    failed_test_code: str,
    error_log: str,
    code_summary: str | None = None,
    model: str = DEFAULT_MODEL,
) -> str:
  """Memperbaiki kandidat unit test yang gagal pada tahap validasi Maven

  dengan strategi khusus untuk Compilation Error vs Assertion/Runtime Error.
  """
  client = _get_client()
  clean_code = strip_java_comments(source_code)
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
        " Trace the original source code carefully and fix the expected oracle"
        " values or invalid inputs so every `@Test` passes on the original"
        " program while keeping strong assertions."
    )

  summary_block = (
      f"## Behavior Summary:\n{code_summary.strip()}\n\n" if code_summary else ""
  )

  prompt = (
      f"# JUnit 4 Test Repair ({error_type})\n"
      f"{repair_directive}\n\n"
      f"{summary_block}"
      f"## Original Source Code (`{class_name}`):\n"
      f"{FENCE}java\n{clean_code}\n{FENCE}\n\n"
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