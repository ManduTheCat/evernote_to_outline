# -*- coding: utf-8 -*-
"""
Evernote(Yarle) → Outline 이관 스크립트 (Windows OK, 단일 파일/전체 모두 지원)
- .md 내 이미지 상대경로 → Outline 첨부 업로드 후 URL 치환
- Obsidian 스타일 ![[...]] 지원
- Yarle 리소스(_resources/<md.stem>.resources/...) 자동 탐색
- 폴더 구조 → Outline 상위 문서 체인 재현(옵션)
- 퍼블리시 옵션 기본 ON
"""

import hashlib
import json
import mimetypes
import re
import time
from pathlib import Path

import requests
from tqdm import tqdm

# -------------------------
# CONFIG (하드코딩)
# -------------------------
OUTLINE_URL   = "https://outline.tmax.co.kr"
API_KEY       = "ol_api_QbDkvn5Lu9kekyJwHs4Bn1xo3urWXgYeMHYgBj"  # 반드시 유효한 키로 교체
COLLECTION_ID = "9eb17646-d359-4eaa-b71f-3ce09c3309e0"  # PS 컬렉션 ID
ROOT_DIR      = r"C:\tibero\notes"

# 단일 파일 테스트: 경로 넣으면 그 파일만 업로드, None이면 ROOT_DIR 전체
SINGLE_TEST_FILE = r"C:\tibero\notes\정종철\shared memory 에러.md"
# SINGLE_TEST_FILE = None

PUBLISH      = False     # 문서 생성 시 publish
MAKE_NESTED  = True     # 폴더 경로를 상위 문서 체인으로 생성
DRY_RUN      = False    # True면 업로드/생성 안 하고 로그만
UPLOAD_DELAY = 0.1      # 첨부 연속 업로드 간 텀(429 완화)
RESOURCES_DIRNAME = "_resources"

# -------------------------
# HTTP / Outline RPC
# -------------------------
SESSION = requests.Session()
SESSION.headers.update({
    "Authorization": f"Bearer {API_KEY}",
    "Accept": "application/json",
})
def _abs_url(url: str) -> str:
    # /api/... 처럼 오면 OUTLINE_URL 붙이기
    if url.startswith("/"):
        return OUTLINE_URL.rstrip("/") + url
    return url

def rpc(method: str, payload: dict, files=None):
    url = f"{OUTLINE_URL}/api/{method}"
    max_retries = 6
    backoff = 1.0

    for attempt in range(max_retries):
        resp = SESSION.post(
            url,
            json=payload if files is None else None,
            data=None if files is None else payload,
            files=files,
            timeout=60,
        )

        if resp.status_code == 429:
            wait = backoff * (2 ** attempt)
            ra = resp.headers.get("Retry-After")
            if ra:
                try:
                    wait = max(wait, float(ra))
                except Exception:
                    pass
            print(f"[RATE LIMIT] {method} 429 → {wait:.1f}s 대기 (try {attempt+1}/{max_retries})")
            time.sleep(wait)
            continue

        if resp.status_code >= 400:
            raise RuntimeError(f"{method} failed: {resp.status_code} {resp.text}")

        if UPLOAD_DELAY and method.startswith("attachments"):
            time.sleep(UPLOAD_DELAY)
        return resp.json()

    raise RuntimeError(f"{method} failed after retries: last={resp.status_code} {resp.text}")

def attachments_create(name: str, content_type: str, size: int, document_id: str | None = None):
    payload = {"name": name, "contentType": content_type, "size": size}
    if document_id:
        payload["documentId"] = document_id
    return rpc("attachments.create", payload)["data"]  # {uploadUrl, form, attachment}

def s3_signed_post(upload_url: str, form_fields: dict, file_path):
    file_path = Path(file_path)
    upload_url_abs = _abs_url(upload_url)

    with open(file_path, "rb") as f:
        files = {"file": (file_path.name, f)}

        # 1) Outline 프록시 업로드 (/api/files.create) → 세션으로 (토큰 포함)
        if upload_url_abs.startswith(OUTLINE_URL.rstrip("/") + "/api/files.create"):
            r = SESSION.post(upload_url_abs, data=form_fields, files=files, timeout=120)
        # 2) S3/MinIO 등 외부 서명 URL → 토큰 없이 생 requests
        else:
            r = requests.post(upload_url_abs, data=form_fields, files=files, timeout=120)

        if r.status_code not in (204, 201, 200):
            raise RuntimeError(f"signed upload failed {r.status_code}: {r.text}")
        
def documents_create(title: str, text: str, collection_id: str, parent_id: str | None = None, publish: bool = False):
    payload = {
        "title": title,
        "text": text,
        "collectionId": collection_id,
        "publish": publish,
    }
    if parent_id:
        payload["parentDocumentId"] = parent_id
    return rpc("documents.create", payload)["data"]

# -------------------------
# 변환/치환 로직
# -------------------------
MD_IMG_PATTERN = re.compile(r"!\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
OBSIDIAN_IMG_PATTERN = re.compile(r"!\[\[([^\]\|]+)(?:\|[^\]]*)?\]\]")

def guess_mime(path: Path) -> str:
    ct, _ = mimetypes.guess_type(str(path))
    return ct or "application/octet-stream"

def is_url(link: str) -> bool:
    return bool(re.match(r"^https?://|^/api/attachments\.redirect", link, re.I))

def find_resource_candidate(md_path: Path, link: str) -> Path | None:
    if is_url(link):
        return None

    p = Path(link)
    if p.is_absolute():
        return p if p.exists() else None

    cand = (md_path.parent / p).resolve()
    if cand.exists():
        return cand

    stem = md_path.stem
    yarle_dir = md_path.parent / RESOURCES_DIRNAME / f"{stem}.resources"
    cand2 = (yarle_dir / p.name).resolve()
    if cand2.exists():
        return cand2

    res_root = md_path.parent / RESOURCES_DIRNAME
    if res_root.exists():
        for hit in res_root.rglob(p.name):
            return hit.resolve()

    return None

def upload_image_get_url(local_path):
    local_path = Path(local_path)
    size = local_path.stat().st_size
    content_type = guess_mime(local_path)
    created = attachments_create(local_path.name, content_type, size)
    upload_url = created["uploadUrl"]
    form = created["form"]
    attachment = created["attachment"]

    if not DRY_RUN:
        s3_signed_post(upload_url, form, local_path)

    url = attachment.get("url")
    if not url:
        attachment_id = form.get("key") or attachment.get("id")
        url = f"/api/attachments.redirect?id={attachment_id}"  # 상대
    return _abs_url(url)  # ← 절대 URL로 보정

def make_parent_chain(collection_id: str, path_parts: list[str], memo: dict) -> str | None:
    parent_id = None
    acc = []
    for part in path_parts:
        part = part.strip()
        if not part:
            continue
        acc.append(part)
        key = "/".join(acc)
        if key in memo:
            parent_id = memo[key]
            continue

        if DRY_RUN:
            doc_id = f"DRY-{hashlib.md5(key.encode()).hexdigest()[:8]}"
        else:
            created = documents_create(part, f"# {part}\n", collection_id, parent_id, publish=False)
            doc_id = created["id"]
        memo[key] = doc_id
        parent_id = doc_id
    return parent_id

def replace_images_in_text(md_path: Path, text: str) -> str:
    def obsidian_repl(m: re.Match) -> str:
        raw = m.group(0)
        link = m.group(1).strip().split("|", 1)[0]
        if is_url(link):
            return f"![]({link})"
        local = find_resource_candidate(md_path, link)
        if not local or not local.exists():
            return raw
        try:
            url = upload_image_get_url(local)
            return f"![]({url})"
        except Exception as e:
            print(f"[WARN] image upload failed (obsidian): {local} → {e}")
            return raw

    def mdimg_repl(m: re.Match) -> str:
        orig = m.group(0)
        link = m.group(1).strip().split("|", 1)[0]
        if is_url(link):
            return orig
        local = find_resource_candidate(md_path, link)
        if not local or not local.exists():
            return orig
        try:
            url = upload_image_get_url(local)
            return orig.replace(m.group(1), url, 1)
        except Exception as e:
            print(f"[WARN] image upload failed (md): {local} → {e}")
            return orig

    text = OBSIDIAN_IMG_PATTERN.sub(obsidian_repl, text)
    text = MD_IMG_PATTERN.sub(mdimg_repl, text)
    return text

def process_md(md_path: Path, collection_id: str, make_nested: bool, parent_memo: dict):
    title = md_path.stem
    try:
        text = md_path.read_text(encoding="utf-8", errors="ignore")
    except UnicodeDecodeError:
        text = md_path.read_text(encoding="cp949", errors="ignore")

    text = replace_images_in_text(md_path, text)

    parent_id = None
    if make_nested:
        try:
            rel_dir = md_path.parent.relative_to(Path(ROOT_DIR))
            parts = [p for p in rel_dir.parts if p not in (".", "")]
            if parts:
                parent_id = make_parent_chain(collection_id, parts, parent_memo)
        except ValueError:
            parent_id = None

    if DRY_RUN:
        print(f"[DRY] would create doc: {title} (parent={parent_id})")
        return None

    created = documents_create(title, text, collection_id, parent_id, publish=PUBLISH)
    return created["id"]

# -------------------------
# 엔트리포인트
# -------------------------
def main():
    parent_memo = {}

    if SINGLE_TEST_FILE:
        md = Path(SINGLE_TEST_FILE)
        print(f"[INFO] 단일 파일 업로드 시작: {md}")
        doc_id = process_md(md, COLLECTION_ID, MAKE_NESTED, parent_memo)
        if doc_id:
            print(f"✅ 업로드 성공: {OUTLINE_URL}/doc/{doc_id}")
        else:
            print("ℹ️ DRY_RUN 모드: 문서 생성 안 함")
        return

    root = Path(ROOT_DIR)
    md_files = list(root.rglob("*.md"))
    md_files.sort(key=lambda p: str(p).lower())

    for md in tqdm(md_files, desc="Uploading"):
        try:
            process_md(md, COLLECTION_ID, MAKE_NESTED, parent_memo)
        except Exception as e:
            print(f"[ERR] {md}: {e}")

if __name__ == "__main__":
    main()
