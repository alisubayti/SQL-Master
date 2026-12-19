#!/usr/bin/env python3
"""
verify_parity.py — regression gate for SQL Master.

Reads docs/problems.json directly (no external source modules), then checks:

  1. Data integrity: unique ids, contiguous seq per level, required fields.
  2. Every solution executes and matches itself under positional grading.
  3. Generated wrong queries are rejected for every problem.
  4. Synthetic grading cases (alias policy, duplicate columns, empty
     results, ordering, float tolerance, single-statement validation,
     PRAGMA query_only mutation guard).
  5. JS parity: the grading engine is *extracted from docs/index.html*
     (between the ENGINE markers) and run under Node + sql.js against all
     298 problems. Skipped with a warning when Node/sql.js is unavailable,
     unless --require-js is passed (CI does this).

Exit code 0 = all checks passed, 1 = failures (listed at the end).
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROBLEMS_PATH = os.path.join(HERE, 'docs', 'problems.json')
INDEX_PATH = os.path.join(HERE, 'docs', 'index.html')

FAILURES = []
WARNINGS = []


def fail(msg):
    FAILURES.append(msg)


def warn(msg):
    WARNINGS.append(msg)


# ── Python mirror of the JS grading engine (docs/index.html, ENGINE block) ──
def tolerant(v):
    return round(v * 1e6) / 1e6 if isinstance(v, (int, float)) else v


def normalize(rows, ordered):
    norm = [json.dumps([tolerant(v) for v in r], separators=(',', ':')) for r in rows]
    return norm if ordered else sorted(norm)


def _cols(result):
    return result[0]['columns'] if result else []


def _rows(result):
    return result[0]['values'] if result else []


def results_match(problem, user_result, sol_result):
    u_cols, s_cols = _cols(user_result), _cols(sol_result)
    if len(u_cols) != len(s_cols):
        return False
    if problem.get('strict_aliases') is True:
        for a, b in zip(u_cols, s_cols):
            if a.strip().lower() != b.strip().lower():
                return False
    u = normalize(_rows(user_result), problem.get('ordered') is True)
    s = normalize(_rows(sol_result), problem.get('ordered') is True)
    return u == s


def row_key(row):
    return json.dumps([tolerant(v) for v in row], separators=(',', ':'))


def values_match(problem, user_result, sol_result):
    return normalize(_rows(user_result), problem.get('ordered') is True) == \
        normalize(_rows(sol_result), problem.get('ordered') is True)


def classify_mismatch(problem, user_result, sol_result):
    if len(_cols(user_result)) != len(_cols(sol_result)):
        return 'columns'
    if results_match(problem, user_result, sol_result):
        return 'match'
    if problem.get('strict_aliases') is True and values_match(problem, user_result, sol_result):
        return 'labels'
    if problem.get('ordered') is True and values_match({'ordered': False}, user_result, sol_result):
        return 'order'
    if len(_rows(user_result)) != len(_rows(sol_result)):
        return 'rows'
    return 'values'


def compute_diff(problem, user_result, sol_result):
    u_rows, s_rows = _rows(user_result), _rows(sol_result)
    diff = {'userCells': [], 'userRows': [], 'solCells': [], 'solRows': []}
    if problem.get('ordered') is True:
        # pure permutation: right rows, wrong order -> nothing to highlight
        if sorted(row_key(r) for r in u_rows) == sorted(row_key(r) for r in s_rows):
            return diff
        for i in range(max(len(u_rows), len(s_rows))):
            ur = u_rows[i] if i < len(u_rows) else None
            sr = s_rows[i] if i < len(s_rows) else None
            width = max(len(ur) if ur else 0, len(sr) if sr else 0)
            for j in range(width):
                if not ur or not sr or tolerant(ur[j]) != tolerant(sr[j]):
                    if ur:
                        diff['userCells'].append(f'{i},{j}')
                    if sr:
                        diff['solCells'].append(f'{i},{j}')
    else:
        pool = {}
        for i, r in enumerate(u_rows):
            pool.setdefault(row_key(r), []).append(i)
        matched = set()
        for i, r in enumerate(s_rows):
            q = pool.get(row_key(r))
            if q:
                matched.add(q.pop(0))
            else:
                diff['solRows'].append(i)
        diff['userRows'] = [i for i in range(len(u_rows)) if i not in matched]
    return diff


def strip_literals_and_comments(sql):
    out, i, n = [], 0, len(sql)
    while i < n:
        c = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ''
        if c == '-' and nxt == '-':
            while i < n and sql[i] != '\n':
                i += 1
        elif c == '/' and nxt == '*':
            i += 2
            while i < n and not (sql[i] == '*' and i + 1 < n and sql[i + 1] == '/'):
                i += 1
            i += 2
        elif c in ("'", '"', '`'):
            q = c
            i += 1
            while i < n:
                if sql[i] == q:
                    if i + 1 < n and sql[i + 1] == q:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            out.append("''")
        else:
            out.append(c)
            i += 1
    return ''.join(out)


def validate_single_statement(sql):
    stripped = re.sub(r';\s*$', '', strip_literals_and_comments(sql).strip())
    return ';' not in stripped


# ── SQLite helpers ──
def fresh_conn(problem):
    conn = sqlite3.connect(':memory:')
    setup = ';\n'.join(s for s in (problem['schema'], problem['data']) if s.strip())
    if setup:
        conn.executescript(setup)
    return conn


def exec_result(conn, sql):
    cur = conn.execute(sql.strip().rstrip(';'))
    cols = [d[0] for d in cur.description] if cur.description else []
    rows = [list(r) for r in cur.fetchall()]
    return [{'columns': cols, 'values': rows}] if cur.description else []


# ── Wrong-query generation (verified against actual data) ──
def generate_wrong_candidates(problem):
    sol = problem['solution'].strip().rstrip(';')
    sol_upper = sol.upper()
    cands = []

    m = re.search(r"(LIKE|GLOB)\s+'([^']+)'", sol)
    if m:
        op, pat = m.group(1), m.group(2)
        exact = pat.replace('%', '').replace('_', '').replace('*', '')
        if exact and ('%' in pat or '_' in pat or '*' in pat):
            cands.append(sol.replace(f"{op} '{pat}'", f"= '{exact}'"))

    for sm in re.findall(r"'([A-Z][a-z]+)'", sol):
        cands.append(sol.replace(f"'{sm}'", f"'{sm.lower()}'"))

    if 'WHERE' not in sol_upper.split('ORDER')[0] and 'HAVING' not in sol_upper:
        if 'ORDER BY' in sol_upper:
            cands.append(sol.replace('ORDER BY', 'WHERE 1=0 ORDER BY'))
        else:
            cands.append(sol + ' WHERE 1=0')

    for op, val in re.findall(r"(>|<|>=|<=)\s*(\d+)", sol):
        if op == '>':
            cands.append(sol.replace(f">{val}", f">{int(val) + 1}"))
        elif op == '<':
            cands.append(sol.replace(f"<{val}", f"<{int(val) - 1}"))

    for lit in re.findall(r"=\s*'([^']+)'", sol):
        cands.append(sol.replace(f"='{lit}'", f"!='{lit}'"))

    # generic mutations: increment each numeric literal; append X to each
    # string literal (essential for DML problems whose solutions are not
    # SELECTs — every candidate is still verified by execution + differ)
    for m in re.finditer(r'\b\d+\b', sol):
        cands.append(sol[:m.start()] + str(int(m.group()) + 1) + sol[m.end():])
        if int(m.group()) != 0:
            cands.append(sol[:m.start()] + str(int(m.group()) * 10) + sol[m.end():])
    # flip the first strict comparison (< -> >), e.g. correlated UPDATEs
    # whose solutions contain no literals at all to mutate
    mflip = re.search(r'(?<![<>])<(?![=>])', sol)
    if mflip:
        cands.append(sol[:mflip.start()] + '>' + sol[mflip.end():])
    # DML fallback: wiping the target table is always a wrong final state
    if problem.get('dml') is True:
        cands.append(f"DELETE FROM {problem['target_table']}")
    for lit in re.findall(r"'([^']*)'", sol):
        if lit:
            cands.append(sol.replace(f"'{lit}'", f"'{lit}X'", 1))

    cands.append(f"SELECT * FROM ({sol}) WHERE 1=0")
    cands.append(sol + ' WHERE 1=0')
    return cands


def run_on_fresh(problem, sql):
    """Execute sql on a fresh DB built from the problem's initial data.
    For DML problems, execute (possibly multi-statement) then capture the
    target table's final contents; for SELECT problems, capture the result."""
    conn = fresh_conn(problem)
    try:
        if problem.get('dml') is True:
            conn.executescript(sql)
            return exec_result(conn, f'SELECT * FROM "{problem["target_table"]}"')
        return exec_result(conn, sql)
    finally:
        conn.close()


def find_wrong_query(problem, sol_result):
    """Return a wrong query that executes and is rejected, or None."""
    for cand in generate_wrong_candidates(problem):
        try:
            wrong_result = run_on_fresh(problem, cand)
        except Exception:
            continue
        if not results_match(problem, wrong_result, sol_result):
            return cand
    return None


# ── Synthetic grading cases ──
def res(cols, rows):
    return [{'columns': cols, 'values': rows}] if cols is not None else []


def synthetic_tests():
    cases = [
        # (name, problem, user, sol, expected)
        ("alias ignored (non-strict)", {}, res(['cnt'], [[10]]), res(['total'], [[10]]), True),
        ("alias enforced (strict)", {'strict_aliases': True}, res(['cnt'], [[10]]), res(['total'], [[10]]), False),
        ("alias exact (strict, case-insensitive)", {'strict_aliases': True}, res(['TOTAL'], [[10]]), res(['total'], [[10]]), True),
        ("duplicate column rejected", {}, res(['total', 'total'], [[10, 10]]), res(['total'], [[10]]), False),
        ("missing column rejected", {}, res(['a'], [[1]]), res(['a', 'b'], [[1, 2]]), False),
        ("empty vs empty, diff col count", {}, res(['a', 'b', 'c'], []), res(['a', 'b'], []), False),
        ("empty vs empty, same col count", {}, res(['x', 'y'], []), res(['a', 'b'], []), True),
        ("unordered shuffle passes", {'ordered': False}, res(['a'], [[1], [2]]), res(['a'], [[2], [1]]), True),
        ("ordered shuffle fails", {'ordered': True}, res(['a'], [[1], [2]]), res(['a'], [[2], [1]]), False),
        ("ordered same order passes", {'ordered': True}, res(['a'], [[1], [2]]), res(['a'], [[1], [2]]), True),
        ("float tolerance accepts 1e-7", {}, res(['a'], [[61.2400001]]), res(['a'], [[61.24]]), True),
        ("float tolerance rejects 1e-4", {}, res(['a'], [[61.2401]]), res(['a'], [[61.24]]), False),
        ("NULL vs 0 differs", {}, res(['a'], [[None]]), res(['a'], [[0]]), False),
        ("extra row rejected", {}, res(['a'], [[1], [2]]), res(['a'], [[1]]), False),
        ("no result set vs rows", {}, [], res(['a'], [[1]]), False),
    ]
    passed = 0
    for name, prob, user, sol, expected in cases:
        got = results_match(prob, user, sol)
        if got == expected:
            passed += 1
        else:
            fail(f"synthetic '{name}': expected {expected}, got {got}")
    stmt_cases = [
        ("single plain", "SELECT 1", True),
        ("trailing semicolon", "SELECT 1;", True),
        ("semicolon in literal", "SELECT ';'", True),
        ("escaped quote literal", "SELECT 'a'';b'", True),
        ("two statements", "SELECT 1; SELECT 2", False),
        ("drop after select", "SELECT 1; DROP TABLE employees", False),
        ("semicolon in line comment", "-- count;\nSELECT 1", True),
        ("semicolon in block comment", "SELECT /* ; */ 1", True),
    ]
    for name, sql, expected in stmt_cases:
        got = validate_single_statement(sql)
        if got == expected:
            passed += 1
        else:
            fail(f"single-statement '{name}': expected {expected}, got {got}")
    # failure classification for diff feedback
    class_cases = [
        ("classify columns", {}, res(['a', 'b'], [[1, 2]]), res(['a'], [[1]]), 'columns'),
        ("classify match", {}, res(['x'], [[1]]), res(['a'], [[1]]), 'match'),
        ("classify labels", {'strict_aliases': True}, res(['x'], [[1]]), res(['a'], [[1]]), 'labels'),
        ("classify order", {'ordered': True}, res(['a'], [[1], [2]]), res(['a'], [[2], [1]]), 'order'),
        ("classify rows", {}, res(['a'], [[1], [2]]), res(['a'], [[1]]), 'rows'),
        ("classify values", {}, res(['a'], [[9]]), res(['a'], [[1]]), 'values'),
    ]
    for name, prob, user, sol, expected in class_cases:
        got = classify_mismatch(prob, user, sol)
        if got == expected:
            passed += 1
        else:
            fail(f"classify '{name}': expected {expected}, got {got}")
    d = compute_diff({'ordered': True}, res(['a', 'b'], [[1, 2], [3, 4]]), res(['a', 'b'], [[1, 9], [3, 4]]))
    if d['userCells'] == ['0,1'] and d['solCells'] == ['0,1'] and not d['userRows']:
        passed += 1
    else:
        fail(f"compute_diff ordered cells: {d}")
    d = compute_diff({}, res(['a'], [[1], [2], [3]]), res(['a'], [[1], [2]]))
    if d['userRows'] == [2] and d['solRows'] == [] and not d['userCells']:
        passed += 1
    else:
        fail(f"compute_diff unordered rows: {d}")
    d = compute_diff({}, res(['a'], [[1], [1]]), res(['a'], [[1]]))
    if d['userRows'] == [1]:
        passed += 1
    else:
        fail(f"compute_diff duplicate-row handling: {d}")
    d = compute_diff({'ordered': True}, res(['a'], [[1], [2]]), res(['a'], [[2], [1]]))
    if not any(d.values()):
        passed += 1
    else:
        fail(f"compute_diff pure permutation should highlight nothing: {d}")
    # PRAGMA query_only mutation guard (system sqlite honours it like sql.js)
    conn = sqlite3.connect(':memory:')
    conn.execute("CREATE TABLE t (x INTEGER)")
    conn.execute("INSERT INTO t VALUES (1)")
    conn.execute('PRAGMA query_only = ON')
    try:
        conn.execute("DELETE FROM t")
        fail("query_only guard: DELETE unexpectedly succeeded")
    except sqlite3.OperationalError:
        passed += 1
    try:
        conn.execute("SELECT * FROM t").fetchall()
        passed += 1
    except Exception as e:
        fail(f"query_only guard: SELECT blocked ({e})")
    conn.close()
    print(f"  synthetic grading cases: {passed} passed")
    return passed


# ── JS parity (extracts the real engine from docs/index.html) ──
def extract_engine():
    html = open(INDEX_PATH, encoding='utf-8').read()
    start = html.find('ENGINE START')
    end = html.find('ENGINE END')
    if start < 0 or end < 0:
        fail("JS engine markers (ENGINE START/END) not found in docs/index.html")
        return None
    start = html.find('\n', start) + 1
    return html[start:end]


JS_TEST = r"""
const fs = require('fs');
const path = require('path');
const initSqlJs = require(SQLJS_PATH);
const problems = JSON.parse(fs.readFileSync(PROBLEMS_TMP, 'utf8'));
ENGINE_BLOCK

function shape(result) { return result && result.length ? result : []; }

async function main() {
  const SQL = await initSqlJs({ locateFile: f => path.join(SQLJS_DIR, f) });
  const failures = [];
  // synthetic cases
  const R = (cols, rows) => cols === null ? [] : [{ columns: cols, values: rows }];
  const cases = [
    ['alias ignored', {}, R(['cnt'], [[10]]), R(['total'], [[10]]), true],
    ['alias strict', { strict_aliases: true }, R(['cnt'], [[10]]), R(['total'], [[10]]), false],
    ['dup column', {}, R(['t', 't'], [[10, 10]]), R(['t'], [[10]]), false],
    ['empty colcount', {}, R(['a', 'b', 'c'], []), R(['a', 'b'], []), false],
    ['ordered shuffle', { ordered: true }, R(['a'], [[1], [2]]), R(['a'], [[2], [1]]), false],
    ['unordered shuffle', {}, R(['a'], [[1], [2]]), R(['a'], [[2], [1]]), true],
  ];
  for (const [name, prob, u, s, exp] of cases) {
    if (resultsMatch(prob, u, s) !== exp) failures.push('synthetic JS: ' + name);
  }
  const stmtCases = [
    ["SELECT ';'", true], ["SELECT 1; SELECT 2", false], ["SELECT 1;", true],
    ["-- ;\nSELECT 1", true], ["SELECT 'a'';b'", true],
  ];
  for (const [sql, exp] of stmtCases) {
    if (validateSingleStatement(sql) !== exp) failures.push('single-stmt JS: ' + JSON.stringify(sql));
  }
  const classCases = [
    ['classify columns', {}, R(['a', 'b'], [[1, 2]]), R(['a'], [[1]]), 'columns'],
    ['classify labels', { strict_aliases: true }, R(['x'], [[1]]), R(['a'], [[1]]), 'labels'],
    ['classify order', { ordered: true }, R(['a'], [[1], [2]]), R(['a'], [[2], [1]]), 'order'],
    ['classify rows', {}, R(['a'], [[1], [2]]), R(['a'], [[1]]), 'rows'],
    ['classify values', {}, R(['a'], [[9]]), R(['a'], [[1]]), 'values'],
  ];
  for (const [name, prob, u, s, exp] of classCases) {
    if (classifyMismatch(prob, u, s) !== exp) failures.push('classify JS: ' + name);
  }
  const od = computeDiff({ ordered: true }, R(['a', 'b'], [[1, 2], [3, 4]]), R(['a', 'b'], [[1, 9], [3, 4]]));
  if (JSON.stringify(od.userCells) !== JSON.stringify(['0,1'])) failures.push('computeDiff JS ordered: ' + JSON.stringify(od));
  const ud = computeDiff({}, R(['a'], [[1], [2], [3]]), R(['a'], [[1], [2]]));
  if (JSON.stringify(ud.userRows) !== JSON.stringify([2])) failures.push('computeDiff JS unordered: ' + JSON.stringify(ud));
  const pd = computeDiff({ ordered: true }, R(['a'], [[1], [2]]), R(['a'], [[2], [1]]));
  if (pd.userCells.length || pd.solCells.length) failures.push('computeDiff JS permutation: ' + JSON.stringify(pd));
  // all problems: solution self-match + exported wrong query rejected.
  // Fresh DB per phase so DML solutions/wrong queries mutate only their own.
  for (const p of problems) {
    const setup = [p.schema, p.data].filter(s => s && s.trim()).join(';\n');
    const build = () => { const d = new SQL.Database(); if (setup) d.exec(setup); return d; };
    const captureDml = (d) => shape(d.exec(`SELECT * FROM "${p.target_table}"`));
    let sol = null;
    try {
      const db = build();
      if (p.dml === true) { db.exec(p.solution); sol = captureDml(db); }
      else sol = shape(db.exec(p.solution.replace(/;\s*$/, '')));
      db.close();
      if (!resultsMatch(p, sol, sol)) failures.push(`P${p.id} solution does not self-match`);
    } catch (e) { failures.push(`P${p.id} solution exec: ${e.message}`); }
    if (p.wrong_sql) {
      try {
        const wdb = build();
        let wrong;
        if (p.dml === true) { wdb.exec(p.wrong_sql); wrong = captureDml(wdb); }
        else {
          // query_only must block mutation and must not block reads
          wdb.run('PRAGMA query_only = ON');
          wrong = shape(wdb.exec(p.wrong_sql.replace(/;\s*$/, '')));
        }
        wdb.close();
        if (sol && resultsMatch(p, wrong, sol)) failures.push(`P${p.id} wrong query ACCEPTED: ${p.wrong_sql.slice(0, 60)}`);
      } catch (e) { failures.push(`P${p.id} wrong-query exec error: ${e.message} :: ${p.wrong_sql.slice(0, 60)}`); }
    }
  }
  console.log('---JS RESULTS---');
  console.log(JSON.stringify({ failures }));
}
main().catch(e => { console.error('INIT FAIL:', e); process.exit(2); });
"""


def run_js_parity(problems_with_wrong, require_js):
    node = shutil.which('node') or shutil.which('nodejs')
    engine = extract_engine()
    sqljs_pkg = os.path.join(HERE, 'node_modules', 'sql.js')
    sqljs_docs = os.path.join(HERE, 'docs')
    if os.path.isdir(sqljs_pkg):
        sqljs_path = sqljs_pkg
        dist = os.path.join(sqljs_pkg, 'dist')
        sqljs_dir = dist if os.path.exists(os.path.join(dist, 'sql-wasm.wasm')) else sqljs_pkg
    elif os.path.exists(os.path.join(sqljs_docs, 'sql-wasm.js')):
        sqljs_path, sqljs_dir = os.path.join(sqljs_docs, 'sql-wasm.js'), sqljs_docs
    else:
        sqljs_path = sqljs_dir = None

    if not node or not sqljs_path or engine is None:
        msg = f"JS parity skipped (node={bool(node)}, sql.js={bool(sqljs_path)}, engine={engine is not None})"
        if require_js:
            fail(msg + " — required by --require-js")
        else:
            warn(msg + " — run with --require-js in CI where Node is installed")
            print(f"  {msg}")
        return False

    code = (JS_TEST
            .replace('SQLJS_PATH', json.dumps(sqljs_path))
            .replace('SQLJS_DIR', json.dumps(sqljs_dir))
            .replace('PROBLEMS_TMP', "'__PROBLEMS_TMP__'")
            .replace('ENGINE_BLOCK', engine))
    with tempfile.TemporaryDirectory() as td:
        problems_tmp = os.path.join(td, 'problems_with_wrong.json')
        # problems_with_wrong already carries wrong_sql; engine needs nothing else
        with open(problems_tmp, 'w') as f:
            json.dump(problems_with_wrong, f)
        code = code.replace('__PROBLEMS_TMP__', problems_tmp)
        test_js = os.path.join(td, 'js_parity_test.js')
        with open(test_js, 'w') as f:
            f.write(code)
        result = subprocess.run([node, test_js], capture_output=True, text=True, timeout=300)
    if result.returncode != 0:
        fail(f"JS parity runner crashed: {result.stderr[:400]}")
        print(result.stdout[:500])
        return True
    payload = None
    lines = result.stdout.splitlines()
    for idx, line in enumerate(lines):
        if line.strip() == '---JS RESULTS---' and idx + 1 < len(lines):
            payload = json.loads(lines[idx + 1])
            break
    if payload is None:
        fail("JS parity: could not parse results")
        print(result.stdout[:500])
        return True
    js_failures = payload.get('failures', [])
    print(f"  JS parity (Node + sql.js, real engine from index.html): "
          f"{len(problems_with_wrong)} problems, {len(js_failures)} failures")
    for fmsg in js_failures[:25]:
        fail(f"JS parity: {fmsg}")
    return True


# ── Data integrity ──
def check_data(problems):
    required = ['id', 'level', 'seq', 'ordered', 'title', 'desc', 'concepts',
                'schema', 'data', 'solution', 'hint']
    ids = set()
    for p in problems:
        for field in required:
            if field not in p:
                fail(f"P{p.get('id', '?')} missing field '{field}'")
        if p.get('id') in ids:
            fail(f"duplicate id {p.get('id')}")
        ids.add(p.get('id'))
        if not isinstance(p.get('ordered'), bool):
            fail(f"P{p.get('id')} ordered is not bool")
        if 'strict_aliases' in p and not isinstance(p['strict_aliases'], bool):
            fail(f"P{p.get('id')} strict_aliases is not bool")
        if p.get('dml') is True:
            tt = p.get('target_table')
            if not isinstance(tt, str) or not tt.strip():
                fail(f"P{p.get('id')} dml problem missing target_table")
            else:
                created = re.findall(r'CREATE\s+TABLE\s+(?:IF NOT EXISTS\s+)?"?(\w+)"?', p.get('schema', ''), re.I)
                if tt not in created:
                    fail(f"P{p.get('id')} target_table '{tt}' not created by schema {created}")
        elif 'target_table' in p:
            fail(f"P{p.get('id')} has target_table without dml=true")
        if p.get('strict_aliases') is True:
            # strict aliasing must be documented exactly in desc
            pass  # per-problem output-column check happens below with sqlite
        for field in ('title', 'desc', 'solution', 'hint'):
            if not str(p.get(field, '')).strip():
                fail(f"P{p.get('id')} empty {field}")
        concepts = p.get('concepts')
        if not isinstance(concepts, list) or not concepts or not all(isinstance(c, str) and c.strip() for c in concepts):
            fail(f"P{p.get('id')} concepts must be a non-empty list of strings")
        elif len(set(concepts)) != len(concepts):
            fail(f"P{p.get('id')} has duplicate concepts: {concepts}")
    levels = {}
    for p in problems:
        levels.setdefault(p['level'], []).append(p['seq'])
    for lv, seqs in sorted(levels.items()):
        if sorted(seqs) != list(range(1, len(seqs) + 1)):
            fail(f"level {lv} seq values not contiguous 1..{len(seqs)}")
    # strict_aliases problems: every output column name must appear in desc
    for p in problems:
        if p.get('strict_aliases') is True:
            conn = fresh_conn(p)
            cur = conn.execute(p['solution'].strip().rstrip(';'))
            cols = [d[0] for d in cur.description]
            conn.close()
            for c in cols:
                if c.lower() not in p['desc'].lower():
                    fail(f"P{p['id']} strict_aliases but output column '{c}' not in desc")
    # ordering heuristic warning (non-fatal): desc demands order, flag off
    allowlist = {318, 326}  # ORDER BY is inside GROUP_CONCAT (value order), not row order
    pat = re.compile(r'\border by\b[^.]*\b(desc|asc|descending|ascending|salary|name|level)\b', re.I)
    for p in problems:
        if not p['ordered'] and p['id'] not in allowlist and pat.search(p['desc']):
            warn(f"P{p['id']} (L{p['level']}#{p['seq']} {p['title'][:30]}) desc mentions ordering but ordered=false")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--require-js', action='store_true',
                    help='fail if Node/sql.js JS parity cannot run (use in CI)')
    ap.add_argument('--skip-js', action='store_true', help='skip JS parity section')
    args = ap.parse_args()

    problems = json.load(open(PROBLEMS_PATH, encoding='utf-8'))
    print(f"Loaded {len(problems)} problems from docs/problems.json")

    print("\n=== Data integrity ===")
    check_data(problems)
    print(f"  levels: {sorted({p['level'] for p in problems})}, ids unique checked")

    print("\n=== Python engine (sqlite3): solution self-match + wrong rejected ===")
    export = []
    no_wrong = []
    for p in problems:
        try:
            sol_result = run_on_fresh(p, p['solution'])
        except Exception as e:
            fail(f"P{p['id']} solution exec: {e}")
            continue
        if not results_match(p, sol_result, sol_result):
            fail(f"P{p['id']} solution does not self-match (python)")
        wrong_sql = find_wrong_query(p, sol_result)
        if wrong_sql is None:
            no_wrong.append(p['id'])
        ep = dict(p)
        ep['wrong_sql'] = wrong_sql
        export.append(ep)
    for pid in no_wrong:
        fail(f"P{pid}: no generated wrong query found that is rejected")
    print(f"  self-match + wrong-rejection checked for {len(export)} problems"
          + (f", {len(no_wrong)} without a rejectable wrong query" if no_wrong else ""))

    print("\n=== Synthetic grading cases ===")
    synthetic_tests()

    js_ran = False
    if not args.skip_js:
        print("\n=== JS parity (real engine extracted from docs/index.html) ===")
        js_ran = run_js_parity(export, args.require_js)

    print("\n=== Summary ===")
    for w in WARNINGS:
        print(f"  WARN: {w}")
    if FAILURES:
        print(f"FAIL: {len(FAILURES)} failure(s)")
        for fmsg in FAILURES[:40]:
            print(f"  - {fmsg}")
        sys.exit(1)
    print(f"PASS: {len(problems)} problems, python + synthetic" +
          (" + JS parity" if js_ran else " (JS parity skipped)") + " all green")
    sys.exit(0)


if __name__ == '__main__':
    main()
