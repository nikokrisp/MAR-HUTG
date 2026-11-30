import argparse
import glob
import json
import os
import shutil
import subprocess
import xml.etree.ElementTree as ET

POM_NS = "http://maven.apache.org/POM/4.0.0"


def load_bug_entries(json_path: str) -> list[dict]:
  with open(json_path, "r", encoding="utf-8") as f:
    raw = f.read().strip()
  if not raw:
    return []
  try:
    data = json.loads(raw)
    return data if isinstance(data, list) else [data]
  except json.JSONDecodeError:
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def extract_cut_from_patch(patch_text: str) -> str | None:
  """Mengambil FQCN kelas Java utama yang dimodifikasi pada bug_patch."""
  for line in patch_text.splitlines():
    if line.startswith("+++ b/") and line.endswith(".java"):
      path = line[6:]
      if "src/main/java/" in path:
        rel = path.split("src/main/java/", 1)[1]
        return rel.removesuffix(".java").replace("/", ".")
  return None


def inject_maven_plugins(pom_path: str) -> None:
  """Menyuntikkan JaCoCo 0.8.12, PITest 1.15.8 (+JUnit 5), JUnit 4, dan Vintage Engine."""
  ET.register_namespace("", POM_NS)
  tree = ET.parse(pom_path)
  root = tree.getroot()
  ns = {"m": POM_NS}

  deps = root.find("m:dependencies", ns)
  if deps is None:
    deps = ET.SubElement(root, f"{{{POM_NS}}}dependencies")
  existing_deps = {
      aid.text
      for d in deps.findall("m:dependency", ns)
      if (aid := d.find("m:artifactId", ns)) is not None and aid.text
  }
  for gid, aid, ver in [
      ("junit", "junit", "4.13.2"),
      ("org.junit.vintage", "junit-vintage-engine", "5.9.2"),
  ]:
    if aid not in existing_deps:
      deps.append(
          ET.fromstring(f"""
          <dependency xmlns="{POM_NS}">
            <groupId>{gid}</groupId>
            <artifactId>{aid}</artifactId>
            <version>{ver}</version>
            <scope>test</scope>
          </dependency>""")
      )

  build = root.find("m:build", ns)
  if build is None:
    build = ET.SubElement(root, f"{{{POM_NS}}}build")
  plugins = build.find("m:plugins", ns)
  if plugins is None:
    plugins = ET.SubElement(build, f"{{{POM_NS}}}plugins")
  existing_plugins = {
      aid.text
      for p in plugins.findall("m:plugin", ns)
      if (aid := p.find("m:artifactId", ns)) is not None and aid.text
  }

  if "jacoco-maven-plugin" not in existing_plugins:
    plugins.append(
        ET.fromstring(f"""
        <plugin xmlns="{POM_NS}">
          <groupId>org.jacoco</groupId>
          <artifactId>jacoco-maven-plugin</artifactId>
          <version>0.8.12</version>
          <executions>
            <execution>
              <id>prepare-agent</id>
              <goals><goal>prepare-agent</goal></goals>
            </execution>
            <execution>
              <id>report</id>
              <phase>test</phase>
              <goals><goal>report</goal></goals>
            </execution>
          </executions>
        </plugin>""")
    )

  if "pitest-maven" not in existing_plugins:
    plugins.append(
        ET.fromstring(f"""
        <plugin xmlns="{POM_NS}">
          <groupId>org.pitest</groupId>
          <artifactId>pitest-maven</artifactId>
          <version>1.15.8</version>
          <dependencies>
            <dependency>
              <groupId>org.pitest</groupId>
              <artifactId>pitest-junit5-plugin</artifactId>
              <version>1.2.1</version>
            </dependency>
          </dependencies>
          <configuration>
            <outputFormats>
              <value>XML</value>
              <value>HTML</value>
            </outputFormats>
          </configuration>
        </plugin>""")
    )

  tree.write(pom_path, encoding="utf-8", xml_declaration=True)


def prepare_dataset(
    bugs_dir: str,
    out_projects_dir: str,
    manifest_out: str,
    limit: int,
    max_per_repo: int = 2,
) -> None:
  os.makedirs(out_projects_dir, exist_ok=True)
  manifest: list[dict] = []
  repo_counts: dict[str, int] = {}
  seen_repo_cuts: set[tuple[str, str]] = set()

  for json_file in sorted(glob.glob(os.path.join(bugs_dir, "*.json"))):
    if len(manifest) >= limit:
      break
    for bug in load_bug_entries(json_file):
      if len(manifest) >= limit:
        break

      repo = bug.get("repository", "")
      clone_url = bug.get("clone_url", "")
      buggy_commit = bug.get("previous_commit_hash", "")
      patched_commit = bug.get("commit_hash", "")
      cut = extract_cut_from_patch(bug.get("bug_patch", ""))

      if not (repo and clone_url and buggy_commit and cut):
        continue

      # Batasi maksimal [k] CUT per repositori & hindari duplikasi CUT identik pada repo sama
      if repo_counts.get(repo, 0) >= max_per_repo:
        continue
      if (repo, cut) in seen_repo_cuts:
        continue

      short_hash = buggy_commit[:10]
      put_name = f"{repo.replace('/', '-')}-{short_hash}"
      proj_dir = os.path.join(out_projects_dir, put_name)
      print(f"\n[Prepare] Memproses {put_name} | CUT: {cut}")

      try:
        if not os.path.exists(proj_dir):
          subprocess.run(
              ["git", "clone", "--quiet", clone_url, proj_dir],
              check=True,
              timeout=180,
          )
        subprocess.run(
            ["git", "checkout", "-f", buggy_commit],
            cwd=proj_dir,
            check=True,
            capture_output=True,
        )

        pom_path = os.path.join(proj_dir, "pom.xml")
        cut_src = os.path.join(
            proj_dir, "src", "main", "java", cut.replace(".", "/") + ".java"
        )
        if not os.path.exists(pom_path) or not os.path.exists(cut_src):
          print(
              f"[SKIP] {put_name}: bukan single-module Maven atau CUT tidak ditemukan."
          )
          shutil.rmtree(proj_dir, ignore_errors=True)
          continue

        # Isolasi tes developer (From-Scratch Protocol)
        dev_tests = os.path.join(proj_dir, "src", "test", "java")
        backup_tests = os.path.join(proj_dir, "src", "test_developer_backup")
        if os.path.exists(dev_tests) and not os.path.exists(backup_tests):
          shutil.move(dev_tests, backup_tests)
        os.makedirs(dev_tests, exist_ok=True)

        inject_maven_plugins(pom_path)

        comp = subprocess.run(
            ["mvn", "-ntp", "clean", "test-compile"],
            cwd=proj_dir,
            capture_output=True,
            text=True,
            timeout=240,
        )
        if comp.returncode != 0:
          print(f"[SKIP] {put_name}: gagal kompilasi di JDK 11.")
          shutil.rmtree(proj_dir, ignore_errors=True)
          continue

        cp_tmp = "/tmp/gitbug_cp.txt"
        subprocess.run(
            [
                "mvn",
                "-ntp",
                "dependency:build-classpath",
                f"-Dmdep.outputFile={cp_tmp}",
            ],
            cwd=proj_dir,
            check=True,
            capture_output=True,
            timeout=180,
        )
        with open(cp_tmp, "r", encoding="utf-8") as cf:
          deps_cp = cf.read().strip()

        full_cp = f"target/classes:{deps_cp}" if deps_cp else "target/classes"
        manifest.append({
            "name": put_name,
            "repository": repo,
            "commit_hash": buggy_commit,
            "patched_commit_hash": patched_commit,
            "project_root": proj_dir,
            "sources_dir": "src/main/java",
            "binaries_dir": "target/classes",
            "classpath": full_cp,
            "cut": cut,
        })
        repo_counts[repo] = repo_counts.get(repo, 0) + 1
        seen_repo_cuts.add((repo, cut))
        print(
            f"[OK] {put_name} lolos JDK 11 "
            f"(repo {repo_counts[repo]}/{max_per_repo}, total {len(manifest)}/{limit})"
        )
      except Exception as e:
        print(f"[SKIP] {put_name}: error -> {e}")
        shutil.rmtree(proj_dir, ignore_errors=True)

  os.makedirs(os.path.dirname(os.path.abspath(manifest_out)), exist_ok=True)
  with open(manifest_out, "w", encoding="utf-8") as out:
    json.dump(manifest, out, indent=2)
  print(
      f"\nSelesai: {len(manifest)} subjek dari {len(repo_counts)} repositori "
      f"siap di {manifest_out}"
  )


if __name__ == "__main__":
  parser = argparse.ArgumentParser()
  parser.add_argument(
      "--bugs-dir", default="/workspace/datasets/gitbug-java-repo/data/bugs"
  )
  parser.add_argument(
      "--projects-dir", default="/workspace/datasets/gitbug_projects"
  )
  parser.add_argument(
      "--out", default="/workspace/app/benchmarks/benchmarks_gitbug.json"
  )
  parser.add_argument("--limit", type=int, default=5)
  parser.add_argument("--max-per-repo", type=int, default=2)
  args = parser.parse_args()
  prepare_dataset(
      args.bugs_dir,
      args.projects_dir,
      args.out,
      args.limit,
      max_per_repo=args.max_per_repo,
  )