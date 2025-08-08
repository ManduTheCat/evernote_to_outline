from pathlib import Path

# 기존 스크립트의 함수 불러오기
from evernote_to_outline import process_md

# ===== 설정 =====
ROOT_DIR = r"C:\tibero\notes"  # 기존 ROOT_DIR
TEST_FILE = r"C:\tibero\notes\정종철\shared memory 에러.md"  # 테스트할 파일 경로
COLLECTION_ID = "9eb17646-d359-4eaa-b71f-3ce09c3309e0"  # Outline에서 대상 컬렉션 ID
# =================

if __name__ == "__main__":
    md_path = Path(TEST_FILE)

    print(f"[INFO] 테스트 업로드 시작: {md_path}")
    process_md(
        md_path=md_path,
        collection_id=COLLECTION_ID,
        make_nested=True,   # 폴더 구조 유지 여부
        parent_memo={}
    )
    print("[INFO] 완료")