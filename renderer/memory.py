"""Lightweight Holographic-style local memory store for phoen-screen voice.

Designed for ARM64 low-resource devices (vince / 2.7 GiB RAM, zero Docker,
zero extra API cost):
  * Local SQLite database (WAL mode) with FTS5 full-text search
  * CJK-friendly bigram + unigram + word indexing for fast Chinese recall
  * Optional HRR (Holographic Reduced Representations) vector-symbolic binding
    via NumPy (float32, 512-dim -> 2 KB/fact) for associative similarity
  * Entity grouping, category tags, trust scoring, hit counters, pinned core
    facts, and contradiction/supersede support

Public API:
  * HolographicMemory(db_path=DEFAULT_DB_PATH)
      - add(content, entity='用户', category='fact', trust=1.0, pinned=False, replace_id=None)
      - search(query, limit=6, category=None)
      - related(entity, limit=8)
      - forget(fact_id=None, query=None)
      - list_recent(limit=15, category=None)
      - profile_summary(max_chars=700)
      - stats()
"""

import hashlib
import math
import os
import re
import sqlite3
import threading
import time

try:
    import numpy as np
    HAS_NUMPY = True
except ImportError:
    np = None
    HAS_NUMPY = False

DEFAULT_DB_PATH = os.environ.get(
    'PHOEN_MEMORY_DB', '/var/lib/phoen-voice-agent/memory.db'
)
HRR_DIM = 512
VALID_CATEGORIES = (
    'profile', 'preference', 'habit', 'fact', 'schedule', 'device', 'note',
)

_RE_CJK = re.compile(r'[\u4e00-\u9fff]+')
_RE_WORD = re.compile(r'[a-zA-Z0-9_]+')


# ---------------------------------------------------------------------------
# CJK-aware tokenization & HRR algebra (optional NumPy)
# ---------------------------------------------------------------------------

def tokenize(text):
    """Extract lowercase ASCII words + CJK unigrams and overlapping bigrams."""
    if not text:
        return []
    toks = []
    seen = set()

    def _push(t):
        if t and t not in seen:
            seen.add(t)
            toks.append(t)

    low = str(text).lower()
    for w in _RE_WORD.findall(low):
        _push(w)
    for seg in _RE_CJK.findall(low):
        n = len(seg)
        if n == 1:
            _push(seg)
        else:
            for i in range(n - 1):
                _push(seg[i:i + 2])
            for ch in seg:
                _push(ch)
    return toks


def _search_index_str(*parts):
    toks = []
    for p in parts:
        if p:
            toks.extend(tokenize(p))
    return ' '.join(toks)


def _seed_vec(token, dim=HRR_DIM):
    """Deterministic unit-norm random vector for a symbol token."""
    h = hashlib.sha256(token.encode('utf-8')).digest()
    seed = int.from_bytes(h[:8], 'little')
    rng = np.random.default_rng(seed)
    v = rng.normal(0.0, 1.0 / math.sqrt(dim), size=dim).astype(np.float32)
    return v


def _hrr_bind(a, b):
    """Circular convolution binding via real FFT."""
    fa = np.fft.rfft(a)
    fb = np.fft.rfft(b)
    return np.fft.irfft(fa * fb, n=len(a)).astype(np.float32)


def encode_hrr(content, entity='', category='fact'):
    """Encode (entity, category, content) as a normalized HRR float32 vector."""
    if not HAS_NUMPY:
        return None
    acc = np.zeros(HRR_DIM, dtype=np.float32)
    # Role-filler bindings for structured fields
    if entity:
        acc += _hrr_bind(_seed_vec('__role__:entity'), _seed_vec('e:' + entity.strip().lower())) * 1.4
    if category:
        acc += _hrr_bind(_seed_vec('__role__:category'), _seed_vec('c:' + category.strip().lower())) * 0.8
    content_role = _seed_vec('__role__:content')
    toks = tokenize(content)[:48]
    for tok in toks:
        weight = 1.2 if len(tok) >= 2 else 0.45
        acc += _hrr_bind(content_role, _seed_vec('t:' + tok)) * weight
    norm = float(np.linalg.norm(acc))
    if norm > 1e-8:
        acc /= norm
    return acc


def encode_query_hrr(query):
    """Encode a free-text query in the content/entity HRR space."""
    if not HAS_NUMPY:
        return None
    acc = np.zeros(HRR_DIM, dtype=np.float32)
    content_role = _seed_vec('__role__:content')
    entity_role = _seed_vec('__role__:entity')
    toks = tokenize(query)[:32]
    for tok in toks:
        w = 1.2 if len(tok) >= 2 else 0.45
        acc += _hrr_bind(content_role, _seed_vec('t:' + tok)) * w
        if len(tok) >= 2:
            acc += _hrr_bind(entity_role, _seed_vec('e:' + tok)) * 0.5
    norm = float(np.linalg.norm(acc))
    if norm > 1e-8:
        acc /= norm
    return acc


def _vec_to_blob(vec):
    if vec is None or not HAS_NUMPY:
        return None
    return vec.astype(np.float32).tobytes()


def _blob_to_vec(blob):
    if not blob or not HAS_NUMPY:
        return None
    return np.frombuffer(blob, dtype=np.float32)


def _token_overlap(a, b):
    sa = set(t for t in tokenize(a) if len(t) >= 2)
    sb = set(t for t in tokenize(b) if len(t) >= 2)
    if not sa or not sb:
        sa = set(tokenize(a))
        sb = set(tokenize(b))
    if not sa or not sb:
        return 0.0
    inter = len(sa & sb)
    return inter / float(min(len(sa), len(sb)))


# ---------------------------------------------------------------------------
# SQLite + FTS5 + HRR Fact Store
# ---------------------------------------------------------------------------

class HolographicMemory:
    def __init__(self, db_path=DEFAULT_DB_PATH):
        self.db_path = db_path
        self._lock = threading.Lock()
        self._has_fts = False
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self):
        with self._lock:
            cur = self._conn.cursor()
            cur.execute('PRAGMA journal_mode=WAL;')
            cur.execute('PRAGMA synchronous=NORMAL;')
            cur.execute('''
                CREATE TABLE IF NOT EXISTS facts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    content TEXT NOT NULL,
                    entity TEXT NOT NULL DEFAULT '用户',
                    category TEXT NOT NULL DEFAULT 'fact',
                    search_text TEXT NOT NULL DEFAULT '',
                    trust REAL NOT NULL DEFAULT 1.0,
                    hits INTEGER NOT NULL DEFAULT 0,
                    pinned INTEGER NOT NULL DEFAULT 0,
                    active INTEGER NOT NULL DEFAULT 1,
                    superseded_by INTEGER,
                    hrr_vec BLOB,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    last_recalled_at REAL
                )
            ''')
            cur.execute(
                'CREATE INDEX IF NOT EXISTS idx_facts_active_cat '
                'ON facts(active, category, updated_at DESC)'
            )
            cur.execute(
                'CREATE INDEX IF NOT EXISTS idx_facts_entity '
                'ON facts(active, entity)'
            )
            try:
                cur.execute('''
                    CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(
                        content, entity, search_text,
                        content='facts', content_rowid='id'
                    )
                ''')
                self._has_fts = True
            except sqlite3.OperationalError:
                self._has_fts = False
            self._conn.commit()

    def _fts_upsert(self, cur, row_id, content, entity, search_text):
        if not self._has_fts:
            return
        try:
            cur.execute(
                'INSERT INTO facts_fts(rowid, content, entity, search_text) VALUES (?, ?, ?, ?)',
                (row_id, content, entity, search_text),
            )
        except Exception:
            pass

    def _fts_delete(self, cur, row_id, content, entity, search_text):
        if not self._has_fts:
            return
        try:
            cur.execute(
                "INSERT INTO facts_fts(facts_fts, rowid, content, entity, search_text) "
                "VALUES ('delete', ?, ?, ?, ?)",
                (row_id, content, entity, search_text),
            )
        except Exception:
            pass

    def _row_to_dict(self, r):
        return {
            'id': r['id'],
            'content': r['content'],
            'entity': r['entity'],
            'category': r['category'],
            'trust': round(float(r['trust']), 2),
            'hits': int(r['hits']),
            'pinned': bool(r['pinned']),
            'updated_at': r['updated_at'],
        }

    def add(self, content, entity='用户', category='fact', trust=1.0,
            pinned=False, replace_id=None):
        """Store a structured fact, deduplicating exact matches and detecting conflicts."""
        content = str(content or '').strip()
        if not content:
            return {'ok': False, 'error': '记忆内容不能为空'}
        entity = str(entity or '用户').strip() or '用户'
        category = str(category or 'fact').strip().lower()
        if category not in VALID_CATEGORIES:
            category = 'fact'
        try:
            trust = max(0.1, min(1.0, float(trust)))
        except Exception:
            trust = 1.0
        pinned_i = 1 if pinned else 0
        now = time.time()
        s_text = _search_index_str(content, entity, category)
        blob = _vec_to_blob(encode_hrr(content, entity, category))

        with self._lock:
            cur = self._conn.cursor()

            # Check exact active duplicate first
            dup = cur.execute(
                'SELECT * FROM facts WHERE active=1 AND content=? AND entity=? LIMIT 1',
                (content, entity),
            ).fetchone()
            if dup is not None and not replace_id:
                new_trust = max(float(dup['trust']), trust)
                new_pin = 1 if (dup['pinned'] or pinned_i) else 0
                cur.execute(
                    'UPDATE facts SET trust=?, pinned=?, updated_at=?, category=? WHERE id=?',
                    (new_trust, new_pin, now, category, dup['id']),
                )
                self._conn.commit()
                return {
                    'ok': True,
                    'status': 'updated_existing',
                    'id': dup['id'],
                    'content': content,
                    'entity': entity,
                    'category': category,
                }

            # Insert new fact
            cur.execute('''
                INSERT INTO facts(content, entity, category, search_text, trust,
                                  hits, pinned, active, hrr_vec, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 0, ?, 1, ?, ?, ?)
            ''', (content, entity, category, s_text, trust, pinned_i, blob, now, now))
            new_id = cur.lastrowid
            self._fts_upsert(cur, new_id, content, entity, s_text)

            # Soft-supersede explicitly replaced fact
            replaced = None
            if replace_id:
                old = cur.execute(
                    'SELECT * FROM facts WHERE id=? AND active=1', (int(replace_id),)
                ).fetchone()
                if old:
                    cur.execute(
                        'UPDATE facts SET active=0, superseded_by=?, updated_at=? WHERE id=?',
                        (new_id, now, old['id']),
                    )
                    self._fts_delete(cur, old['id'], old['content'], old['entity'], old['search_text'])
                    replaced = {'id': old['id'], 'content': old['content']}

            # Surface potential conflicts (same entity + category with high token overlap)
            conflicts = []
            if not replace_id:
                cands = cur.execute(
                    'SELECT id, content, category FROM facts '
                    'WHERE active=1 AND id!=? AND entity=? AND category=? '
                    'ORDER BY updated_at DESC LIMIT 20',
                    (new_id, entity, category),
                ).fetchall()
                for c in cands:
                    ov = _token_overlap(content, c['content'])
                    if 0.45 <= ov < 1.0:
                        conflicts.append({'id': c['id'], 'content': c['content']})
                        if len(conflicts) >= 3:
                            break

            self._conn.commit()

        out = {
            'ok': True,
            'status': 'saved',
            'id': new_id,
            'content': content,
            'entity': entity,
            'category': category,
            'pinned': bool(pinned_i),
        }
        if replaced:
            out['replaced'] = replaced
        if conflicts:
            out['possible_conflicts'] = conflicts
        return out

    def search(self, query, limit=6, category=None):
        """Hybrid recall: FTS5 bigram + substring + HRR cosine + trust + recency."""
        query = str(query or '').strip()
        if not query:
            return self.list_recent(limit=limit, category=category)
        limit = max(1, min(30, int(limit or 6)))
        q_toks = tokenize(query)
        q_low = query.lower()
        q_vec = encode_query_hrr(query)
        now = time.time()

        with self._lock:
            cur = self._conn.cursor()
            fts_ids = {}
            if self._has_fts and q_toks:
                safe = [re.sub(r'[^a-zA-Z0-9_\u4e00-\u9fff]', '', t) for t in q_toks[:16]]
                safe = [t for t in safe if t]
                if safe:
                    fts_q = ' OR '.join('"%s"' % t for t in safe)
                    try:
                        rows = cur.execute(
                            'SELECT rowid, bm25(facts_fts) AS rank '
                            'FROM facts_fts WHERE facts_fts MATCH ? LIMIT 40',
                            (fts_q,),
                        ).fetchall()
                        for r in rows:
                            fts_ids[int(r['rowid'])] = max(0.0, -float(r['rank']))
                    except Exception:
                        pass

            sql = 'SELECT * FROM facts WHERE active=1'
            params = []
            if category and category in VALID_CATEGORIES:
                sql += ' AND category=?'
                params.append(category)
            sql += ' ORDER BY updated_at DESC LIMIT 300'
            all_rows = cur.execute(sql, params).fetchall()

            scored = []
            for r in all_rows:
                rid = int(r['id'])
                content = r['content']
                entity = r['entity']
                c_low = (content + ' ' + entity).lower()

                sub_score = 1.0 if q_low in c_low else 0.0
                ov_score = _token_overlap(query, content + ' ' + entity)
                fts_score = min(1.0, fts_ids.get(rid, 0.0) / 8.0)

                hrr_score = 0.0
                if q_vec is not None and r['hrr_vec']:
                    rv = _blob_to_vec(r['hrr_vec'])
                    if rv is not None and len(rv) == len(q_vec):
                        hrr_score = max(0.0, float(np.dot(q_vec, rv)))

                age_days = max(0.0, (now - float(r['updated_at'])) / 86400.0)
                recency = 1.0 / (1.0 + age_days / 45.0)
                trust = float(r['trust'])

                total = (
                    sub_score * 1.35
                    + ov_score * 1.10
                    + fts_score * 0.90
                    + hrr_score * 0.70
                    + recency * 0.12
                    + trust * 0.08
                )
                # Require at least some lexical or strong associative signal
                if sub_score > 0 or ov_score >= 0.2 or fts_score > 0 or hrr_score >= 0.18:
                    scored.append((total, r))

            scored.sort(key=lambda x: x[0], reverse=True)
            chosen = scored[:limit]
            if chosen:
                ids = [int(r['id']) for _, r in chosen]
                cur.execute(
                    'UPDATE facts SET hits=hits+1, last_recalled_at=? WHERE id IN (%s)'
                    % ','.join('?' * len(ids)),
                    [now] + ids,
                )
                self._conn.commit()

        results = []
        for sc, r in chosen:
            d = self._row_to_dict(r)
            d['score'] = round(float(sc), 3)
            results.append(d)
        return results

    def related(self, entity, limit=8):
        entity = str(entity or '').strip()
        if not entity:
            return []
        with self._lock:
            rows = self._conn.execute(
                'SELECT * FROM facts WHERE active=1 AND (entity=? OR entity LIKE ? OR content LIKE ?) '
                'ORDER BY pinned DESC, updated_at DESC LIMIT ?',
                (entity, '%' + entity + '%', '%' + entity + '%', max(1, min(30, int(limit)))),
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def list_recent(self, limit=15, category=None):
        sql = 'SELECT * FROM facts WHERE active=1'
        params = []
        if category and category in VALID_CATEGORIES:
            sql += ' AND category=?'
            params.append(category)
        sql += ' ORDER BY pinned DESC, updated_at DESC LIMIT ?'
        params.append(max(1, min(50, int(limit))))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def forget(self, fact_id=None, query=None):
        """Soft-delete a memory by exact ID or closest matching query."""
        now = time.time()
        target = None
        if fact_id is not None:
            try:
                fid = int(fact_id)
            except Exception:
                return {'ok': False, 'error': '无效的记忆 ID'}
            with self._lock:
                target = self._conn.execute(
                    'SELECT * FROM facts WHERE id=? AND active=1', (fid,)
                ).fetchone()
        elif query:
            matches = self.search(query, limit=1)
            if matches:
                with self._lock:
                    target = self._conn.execute(
                        'SELECT * FROM facts WHERE id=? AND active=1', (matches[0]['id'],)
                    ).fetchone()
        if not target:
            return {'ok': False, 'error': '未找到匹配的记忆'}

        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                'UPDATE facts SET active=0, updated_at=? WHERE id=?', (now, target['id'])
            )
            self._fts_delete(cur, target['id'], target['content'], target['entity'], target['search_text'])
            self._conn.commit()
        return {'ok': True, 'forgotten': {'id': target['id'], 'content': target['content']}}

    def profile_summary(self, max_chars=700):
        """Compact summary of pinned & core preference facts for system prompt."""
        with self._lock:
            rows = self._conn.execute('''
                SELECT id, content, entity, category, pinned
                FROM facts
                WHERE active=1 AND (pinned=1 OR category IN ('profile', 'preference', 'habit', 'device'))
                ORDER BY pinned DESC, hits DESC, updated_at DESC
                LIMIT 18
            ''').fetchall()
        if not rows:
            return ''
        lines = []
        total = 0
        for r in rows:
            line = '- [%s] %s' % (r['entity'], r['content'])
            if total + len(line) + 1 > max_chars:
                break
            lines.append(line)
            total += len(line) + 1
        return '\n'.join(lines)

    def stats(self):
        with self._lock:
            active = self._conn.execute('SELECT COUNT(*) FROM facts WHERE active=1').fetchone()[0]
            pinned = self._conn.execute('SELECT COUNT(*) FROM facts WHERE active=1 AND pinned=1').fetchone()[0]
        try:
            size_kb = round(os.path.getsize(self.db_path) / 1024.0, 1)
        except OSError:
            size_kb = 0.0
        return {
            'ok': True,
            'active_facts': int(active),
            'pinned_facts': int(pinned),
            'db_size_kb': size_kb,
            'hrr_enabled': HAS_NUMPY,
            'fts5_enabled': self._has_fts,
        }


_singleton = None
_singleton_lock = threading.Lock()


def get_memory():
    global _singleton
    with _singleton_lock:
        if _singleton is None:
            _singleton = HolographicMemory()
        return _singleton
