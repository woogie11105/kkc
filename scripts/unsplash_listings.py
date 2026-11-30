#!/usr/bin/env python3
"""
Unsplash API로 원룸/투룸 매물 사진을 받아 매물별 폴더로 정리하는 스크립트.
표준 라이브러리만 사용 (pip 설치 필요 없음, Python 3.8+).

사용법
  1. https://unsplash.com/developers 에서 New Application 등록 → Access Key 복사
  2. 환경변수 설정
       macOS/Linux : export UNSPLASH_ACCESS_KEY=발급받은키
       Windows     : set UNSPLASH_ACCESS_KEY=발급받은키
  3. python scripts/unsplash_listings.py

  옵션 예: python scripts/unsplash_listings.py --listings 20 --tworoom-ratio 0.3 --width 800

결과 (기본 data/raw/listing_photos/, 커밋 안 됨)
  listing_photos/
    _pool/            구도별 원본 사진 + manifest.json (이어받기용, 지우지 마세요)
    listing_001/      01_main.webp, 02_kitchen.webp ...
    listing_002/
    listings.json     매물별 사진 경로 + 작가 크레딧

참고
  - 데모 키는 시간당 50회 요청 한도가 있습니다. 한도에 걸리면 받은 데까지 저장하고
    멈추니, 1시간 뒤 같은 명령을 다시 실행하면 이어서 받습니다.
  - Unsplash 가이드라인에 따라 사진마다 download 엔드포인트를 호출합니다.
"""
import argparse
import json
import os
import random
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = "https://api.unsplash.com"
APP_NAME = "realestate_app_demo"  # 크레딧 링크의 utm_source 값

# 구도별 검색어와 모을 장수 (필요하면 검색어/장수를 바꾸세요)
CATEGORIES = {
    "main":     {"query": "studio apartment interior",       "count": 20},  # 원룸 대표사진
    "living":   {"query": "small living room apartment",     "count": 8},   # 투룸 대표사진(거실)
    "room":     {"query": "small bedroom minimal",           "count": 8},
    "kitchen":  {"query": "small apartment kitchen",         "count": 10},
    "bath":     {"query": "small bathroom white",            "count": 8},
    "window":   {"query": "apartment window sunlight room",  "count": 8},
    "exterior": {"query": "apartment building exterior",     "count": 8},
}

# 매물 유형별 사진 구성: (파일 이름, 가져올 구도)
ONEROOM_SHOTS = [("main", "main"), ("kitchen", "kitchen"), ("bath", "bath"),
                 ("window", "window"), ("exterior", "exterior")]
TWOROOM_SHOTS = [("main", "living"), ("room1", "room"), ("room2", "room"),
                 ("kitchen", "kitchen"), ("bath", "bath"), ("exterior", "exterior")]


class RateLimited(Exception):
    pass


def api_get(url, key, params=None):
    """Unsplash API GET. (응답 JSON, 남은 요청 수) 반환."""
    if not url.startswith("http"):
        url = API + url
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={
        "Authorization": f"Client-ID {key}",
        "Accept-Version": "v1",
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            remaining = r.headers.get("X-Ratelimit-Remaining")
            return json.load(r), (int(remaining) if remaining is not None else None)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            sys.exit("❌ Access Key가 올바르지 않습니다. UNSPLASH_ACCESS_KEY를 확인하세요.")
        if e.code in (403, 429):
            raise RateLimited()
        raise


def download_file(url, dest):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as f:
        shutil.copyfileobj(r, f)


def load_manifest(path):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def save_manifest(path, manifest):
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


def fill_pools(key, out, width):
    """구도별로 사진을 모은다. 완료되면 True, 한도에 걸려 멈추면 False."""
    pool_dir = out / "_pool"
    pool_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = pool_dir / "manifest.json"
    manifest = load_manifest(manifest_path)
    seen = {p["id"] for items in manifest.values() for p in items}  # 구도 간 중복 방지

    try:
        for cat, cfg in CATEGORIES.items():
            items = manifest.setdefault(cat, [])
            if len(items) >= cfg["count"]:
                print(f"✓ {cat}: {len(items)}장 (완료)")
                continue
            (pool_dir / cat).mkdir(exist_ok=True)
            page = 1
            while len(items) < cfg["count"]:
                data, remaining = api_get("/search/photos", key, {
                    "query": cfg["query"], "per_page": 30, "page": page,
                    "orientation": "landscape", "content_filter": "high",
                })
                results = data.get("results", [])
                if not results:
                    print(f"⚠ {cat}: 검색 결과가 부족합니다 ({len(items)}장). 검색어를 바꿔보세요.")
                    break
                for photo in results:
                    if len(items) >= cfg["count"]:
                        break
                    if photo["id"] in seen:
                        continue
                    if remaining is not None and remaining <= 1:
                        raise RateLimited()
                    img_url = photo["urls"]["raw"] + "&" + urllib.parse.urlencode(
                        {"w": width, "q": 75, "fm": "webp", "fit": "max"})
                    rel = f"_pool/{cat}/{photo['id']}.webp"
                    download_file(img_url, out / rel)
                    # Unsplash 가이드라인: 다운로드 시 download_location 호출
                    _, remaining = api_get(photo["links"]["download_location"], key)
                    user = photo["user"]
                    items.append({
                        "id": photo["id"],
                        "file": rel,
                        "author": user["name"],
                        "author_url": f"{user['links']['html']}?utm_source={APP_NAME}&utm_medium=referral",
                        "photo_url": photo["links"]["html"],
                    })
                    seen.add(photo["id"])
                    save_manifest(manifest_path, manifest)
                    print(f"  {cat}: {len(items)}/{cfg['count']}  (남은 요청 {remaining})")
                page += 1
            print(f"✓ {cat}: {len(items)}장")
    except RateLimited:
        save_manifest(manifest_path, manifest)
        total = sum(len(v) for v in manifest.values())
        print(f"\n⏸ 시간당 요청 한도에 도달했습니다. 지금까지 {total}장 저장됨.")
        print("   1시간 뒤 같은 명령을 다시 실행하면 이어서 받습니다.")
        return False
    save_manifest(manifest_path, manifest)
    return True


def build_listings(out, n_listings, tworoom_ratio, seed):
    manifest = load_manifest(out / "_pool" / "manifest.json")
    for cat in CATEGORIES:
        if not manifest.get(cat):
            sys.exit(f"❌ '{cat}' 사진이 없습니다. 먼저 사진 받기를 완료하세요.")

    rng = random.Random(seed)
    n_two = round(n_listings * tworoom_ratio)
    types = ["투룸"] * n_two + ["원룸"] * (n_listings - n_two)
    rng.shuffle(types)

    # 대표사진은 매물끼리 최대한 겹치지 않게 순서대로 배정
    main_queue = {c: rng.sample(manifest[c], len(manifest[c])) for c in ("main", "living")}
    main_idx = {"main": 0, "living": 0}

    for old in out.glob("listing_*"):
        shutil.rmtree(old)

    listings = []
    for i, typ in enumerate(types, 1):
        lid = f"listing_{i:03d}"
        ldir = out / lid
        ldir.mkdir()
        shots = TWOROOM_SHOTS if typ == "투룸" else ONEROOM_SHOTS
        used = set()
        photos = []
        for n, (label, cat) in enumerate(shots, 1):
            if label == "main":
                q = main_queue[cat]
                pick = q[main_idx[cat] % len(q)]
                main_idx[cat] += 1
            else:
                candidates = [p for p in manifest[cat] if p["id"] not in used] or manifest[cat]
                pick = rng.choice(candidates)
            used.add(pick["id"])
            fname = f"{n:02d}_{label}.webp"
            shutil.copy(out / pick["file"], ldir / fname)
            photos.append({
                "path": f"{lid}/{fname}",
                "shot": label,
                "credit": {"name": pick["author"], "link": pick["author_url"],
                           "photo": pick["photo_url"]},
            })
        listings.append({"id": lid, "type": typ, "thumbnail": photos[0]["path"], "photos": photos})

    (out / "listings.json").write_text(
        json.dumps(listings, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n✅ 매물 {len(listings)}개 생성 (원룸 {n_listings - n_two}, 투룸 {n_two})")
    print(f"   폴더: {out.resolve()}")
    print(f"   데이터: {(out / 'listings.json').resolve()}")


def main():
    ap = argparse.ArgumentParser(description="Unsplash 원룸/투룸 매물 사진 받기")
    ap.add_argument("--listings", type=int, default=20, help="만들 매물 수 (기본 20)")
    ap.add_argument("--tworoom-ratio", type=float, default=0.3, help="투룸 비율 (기본 0.3)")
    ap.add_argument("--width", type=int, default=800, help="사진 가로 픽셀 (기본 800)")
    ap.add_argument("--out", default=str(ROOT / "data/raw/listing_photos"),
                    help="저장 폴더 (기본 data/raw/listing_photos)")
    ap.add_argument("--seed", type=int, default=42, help="매물 구성 랜덤 시드")
    ap.add_argument("--build-only", action="store_true",
                    help="사진은 받지 않고 이미 받은 사진으로 매물 폴더만 다시 구성")
    args = ap.parse_args()

    out = Path(args.out)
    if not args.build_only:
        key = os.environ.get("UNSPLASH_ACCESS_KEY")
        if not key:
            sys.exit("❌ UNSPLASH_ACCESS_KEY 환경변수를 설정하세요. (파일 상단 사용법 참고)")
        total = sum(c["count"] for c in CATEGORIES.values())
        print(f"사진 {total}장을 모읍니다. (요청 약 {total + len(CATEGORIES)}회, 데모 키는 시간당 50회)\n")
        if not fill_pools(key, out, args.width):
            return
    build_listings(out, args.listings, args.tworoom_ratio, args.seed)


if __name__ == "__main__":
    main()
