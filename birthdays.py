# ============================================================
# Galaksia Birthdays Story Poster
# ============================================================

import io
import os
import re
import sys
import json
import time
import random
import unicodedata
import difflib
from datetime import datetime

import requests
import gspread
import torch
from torchvision import transforms
from transformers import AutoModelForImageSegmentation

from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageOps, ImageChops

try:
    from pillow_heif import register_heif_opener, read_heif
    register_heif_opener()
except Exception as e:
    read_heif = None
    print("  [heic] pillow-heif not available: %s" % e)

try:
    import fitz
except ImportError:
    fitz = None


# ============================================================
# CONFIG
# ============================================================

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

CREDENTIALS_FILE = "credentials.json"

PERSONAL_INFO_SS_ID = "1XVwxahQCx6DkVceeQn7nvvukobHgOMmVGlDA7w7MgyM"
PERSONAL_INFO_TAB = "Personal Info"
INDEX_TAB = "Index"

ASSETS_FOLDER_ID = "1-MAJwpIAjQvzXQdsPdqmkX4NGrM8YFt5"
BACKGROUND_FILE_STEM = "birthday"

PLAYER_PHOTOS_ROOT_FOLDER_ID = "1xyUCnKlA_AQUU2g99y8D4jb2Yr4MOd1s"
FLAGS_FOLDER_ID = "1a86OhVTr1hr93ri2w67o7-nGZishLLS2"

OUTPUT_DIR = "output/birthdays"
MANIFEST_FILE = os.path.join(OUTPUT_DIR, "birthday_manifest.json")

GITHUB_REPO_RAW_BASE = (
    "https://raw.githubusercontent.com/"
    "expediansunited-coder/galaksia-birthdays/main/"
)

META_CONFIG_BY_DEST = {
    "main": "meta_config_11aside.json",
    "6": "meta_config_6aside.json",
    "bb": "meta_config_basketball.json",
}

GRAPH = "https://graph.facebook.com/v20.0"

STORY_W = 1080
STORY_H = 1920

TEAM_COLUMNS_BY_DEST = {
    "main": ["11A", "11B"],
    "6": ["6A", "6B", "6C", "6D", "VETs"],
    "bb": ["BB A", "BB B"],
}

SPECIAL_DEST_MAP = {
    "main": "main",
    "6": "6",
    "bb": "bb",
    "basketball": "bb",
}

COACH_MARKERS = {"c", "s"}

NORMAL_PHOTO_PRIORITY = ["bday", "motm", "front", "right", "left"]

COACH_PHOTO_PRIORITY = [
    "coach bday",
    "coach motm",
    "coach front",
    "coach right",
    "coach left",
    "bday",
    "motm",
    "front",
    "right",
    "left",
]

FONT_FIRST_CANDIDATES = [
    os.path.join(SCRIPT_DIR, "_etna.ttf"),
]

FONT_LAST_CANDIDATES = [
    os.path.join(SCRIPT_DIR, "signature.ttf"),
]

WHITE = (255, 255, 255, 255)
BLACK = (0, 0, 0, 255)
GREEN = (25, 190, 35, 255)


# ============================================================
# AUTH
# ============================================================

def get_creds():
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    return Credentials.from_service_account_file(CREDENTIALS_FILE, scopes=scopes)


def get_gspread_client():
    return gspread.authorize(get_creds())


def get_drive_service():
    return build("drive", "v3", credentials=get_creds())


def load_meta_config(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


# ============================================================
# HELPERS
# ============================================================

def _norm(s):
    if not s:
        return ""
    s = unicodedata.normalize("NFKD", str(s))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def normalize_fuzzy(s):
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = s.encode("ascii", "ignore").decode("ascii")
    s = s.lower()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return s.strip()


def strip_extension(filename):
    return os.path.splitext(filename)[0]


def safe_filename(value):
    return re.sub(r"[^A-Za-z0-9]+", "_", str(value or "").strip()).strip("_")


def clean_text(value):
    return re.sub(r"\s+", " ", str(value or "").replace("\xa0", " ")).strip()


def parse_us_birthdate(value):
    s = str(value or "").strip()
    if not s:
        return None

    s = s.split(" ")[0]

    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%-m/%-d/%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except Exception:
            continue

    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{2,4})$", s)
    if m:
        month = int(m.group(1))
        day = int(m.group(2))
        year = int(m.group(3))
        if year < 100:
            year += 2000
        try:
            return datetime(year, month, day).date()
        except Exception:
            return None

    return None


def is_birthday_today(value):
    d = parse_us_birthdate(value)
    if not d:
        return False

    today = datetime.now().date()
    return d.month == today.month and d.day == today.day


def split_display_name(full_name):
    parts = [p for p in str(full_name or "").strip().split() if p]

    if len(parts) >= 4:
        return " ".join(parts[:2]), " ".join(parts[2:4])

    if len(parts) == 3:
        if len(parts[1]) <= 4:
            return parts[0], f"{parts[1]} {parts[2]}"
        return parts[0], parts[2]

    if len(parts) == 2:
        return parts[0], parts[1]

    if len(parts) == 1:
        return parts[0], ""

    return "", ""


# ============================================================
# DRIVE
# ============================================================

def list_folder_files(drive, folder_id):
    out = []
    page_token = None

    while True:
        resp = drive.files().list(
            q=f"'{folder_id}' in parents and trashed = false",
            fields="nextPageToken, files(id,name,mimeType)",
            pageToken=page_token,
        ).execute()

        out.extend(resp.get("files", []))
        page_token = resp.get("nextPageToken")

        if not page_token:
            break

    return out


def list_children(drive, parent_id, only_folders=False, only_files=False):
    query = f"'{parent_id}' in parents and trashed = false"

    if only_folders:
        query += " and mimeType = 'application/vnd.google-apps.folder'"
    elif only_files:
        query += " and mimeType != 'application/vnd.google-apps.folder'"

    out = []
    page_token = None

    while True:
        resp = drive.files().list(
            q=query,
            fields="nextPageToken, files(id,name,mimeType)",
            pageToken=page_token,
        ).execute()

        out.extend(resp.get("files", []))
        page_token = resp.get("nextPageToken")

        if not page_token:
            break

    return out


def download_file_bytes(drive, file_id):
    request = drive.files().get_media(fileId=file_id)
    buf = io.BytesIO()
    downloader = MediaIoBaseDownload(buf, request)

    done = False
    while not done:
        status, done = downloader.next_chunk()

    return buf.getvalue()


def find_file_by_stem(drive, parent_folder_id, target_stem):
    files = list_children(drive, parent_folder_id, only_files=True)
    if not files:
        return None

    target_norm = normalize_fuzzy(target_stem)

    exact = [
        f for f in files
        if normalize_fuzzy(strip_extension(f["name"])) == target_norm
    ]

    if exact:
        return exact[0]

    contains = [
        f for f in files
        if target_norm in normalize_fuzzy(strip_extension(f["name"]))
        or normalize_fuzzy(strip_extension(f["name"])) in target_norm
    ]

    if len(contains) == 1:
        return contains[0]

    if len(contains) > 1:
        return min(contains, key=lambda f: len(f["name"]))

    best_match = None
    best_ratio = 0.0

    for f in files:
        ratio = difflib.SequenceMatcher(
            None,
            target_norm,
            normalize_fuzzy(strip_extension(f["name"])),
        ).ratio()

        if ratio > best_ratio:
            best_ratio = ratio
            best_match = f

    if best_match and best_ratio >= 0.5:
        return best_match

    return None


def load_image_from_bytes(data, filename="", svg_width=1000):
    name = (filename or "").lower()

    if name.endswith(".svg"):
        fitz_err = None

        if fitz is not None:
            try:
                doc = fitz.open(stream=data, filetype="svg")
                page = doc[0]
                zoom = svg_width / page.rect.width
                matrix = fitz.Matrix(zoom, zoom)
                pix = page.get_pixmap(matrix=matrix, alpha=True)
                png_bytes = pix.tobytes("png")

                img = Image.open(io.BytesIO(png_bytes))
                img.load()
                return img.convert("RGBA")
            except Exception as e:
                fitz_err = e

        try:
            import cairosvg
            png_bytes = cairosvg.svg2png(bytestring=data, output_width=svg_width)
            img = Image.open(io.BytesIO(png_bytes))
            img.load()
            return img.convert("RGBA")
        except Exception as cairo_err:
            raise RuntimeError(
                f"Could not decode SVG '{filename}'. "
                f"PyMuPDF error: {fitz_err}; CairoSVG error: {cairo_err}"
            )

    try:
        img = Image.open(io.BytesIO(data))
        img = ImageOps.exif_transpose(img)
        img.load()
        return img.convert("RGBA")
    except Exception as pil_err:
        if read_heif is not None:
            try:
                heif = read_heif(data)
                img = Image.frombytes(heif.mode, heif.size, heif.data, "raw")
                return img.convert("RGBA")
            except Exception as heif_err:
                raise RuntimeError(
                    f"Could not decode image '{filename}'. "
                    f"Pillow error: {pil_err}; HEIF error: {heif_err}"
                )

        raise RuntimeError(
            f"Could not decode image '{filename}'. Pillow error: {pil_err}"
        )


def load_drive_image_by_stem(drive, folder_id, stem):
    f = find_file_by_stem(drive, folder_id, stem)
    if not f:
        raise RuntimeError(f"Could not find '{stem}' in Drive folder {folder_id}")

    raw = download_file_bytes(drive, f["id"])
    return load_image_from_bytes(raw, filename=f["name"])


# ============================================================
# PLAYER PHOTO
# ============================================================

BIR_DEVICE = "cuda" if torch.cuda.is_available() else "cpu"
_BIR_MODEL = None

_BIR_TRANSFORM = transforms.Compose([
    transforms.Resize((1024, 1024)),
    transforms.ToTensor(),
    transforms.Normalize(
        [0.485, 0.456, 0.406],
        [0.229, 0.224, 0.225],
    ),
])


def get_birefnet_model():
    global _BIR_MODEL

    if _BIR_MODEL is None:
        print(f"Loading BiRefNet on {BIR_DEVICE}...")

        _BIR_MODEL = AutoModelForImageSegmentation.from_pretrained(
            "ZhengPeng7/BiRefNet",
            trust_remote_code=True,
        )

        _BIR_MODEL = _BIR_MODEL.to(BIR_DEVICE)
        _BIR_MODEL = _BIR_MODEL.float()
        _BIR_MODEL.eval()

    return _BIR_MODEL


def remove_bg_birefnet_from_image(image):
    image = image.convert("RGB")
    original_size = image.size

    model = get_birefnet_model()

    input_tensor = _BIR_TRANSFORM(image).unsqueeze(0)
    input_tensor = input_tensor.to(device=BIR_DEVICE, dtype=torch.float32)

    with torch.no_grad():
        pred = model(input_tensor)[-1].sigmoid().detach().cpu()[0].squeeze()

    mask = transforms.ToPILImage()(pred.float())
    mask = mask.resize(original_size, Image.LANCZOS)

    out = image.convert("RGBA")
    out.putalpha(mask)

    return out


def crop_to_content(img):
    img = img.convert("RGBA")
    bbox = img.split()[3].getbbox()
    return img.crop(bbox) if bbox else img


def fade_bottom(img, fade_frac=0.28):
    img = img.convert("RGBA")
    w, h = img.size
    fade_h = int(h * fade_frac)

    if fade_h <= 0:
        return img

    alpha = img.split()[3]
    apx = alpha.load()

    start_y = h - fade_h

    for y in range(start_y, h):
        factor = 1 - ((y - start_y) / fade_h)
        factor = max(0, min(1, factor))

        for x in range(w):
            apx[x, y] = int(apx[x, y] * factor)

    img.putalpha(alpha)
    return img

def green_bottom_blend(img, fade_frac=0.38, max_green=55, max_alpha_drop=55):
    img = img.convert("RGBA")
    w, h = img.size

    blend_h = int(h * fade_frac)
    if blend_h <= 0:
        return img

    start_y = h - blend_h
    px = img.load()

    for y in range(start_y, h):
        t = (y - start_y) / max(1, blend_h - 1)

        green_add = int(max_green * t)
        alpha_drop = int(max_alpha_drop * t)

        for x in range(w):
            r, g, b, a = px[x, y]

            if a <= 0:
                continue

            g = min(255, g + green_add)
            a = max(0, a - alpha_drop)

            px[x, y] = (r, g, b, a)

    return img


def add_player_shadow(img, offset_x=28, offset_y=10, blur_radius=22, opacity=130):
    img = img.convert("RGBA")

    alpha = img.split()[3]

    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    shadow_alpha = alpha.filter(ImageFilter.GaussianBlur(blur_radius))
    shadow_alpha = shadow_alpha.point(lambda p: int(p * (opacity / 255)))
    shadow.putalpha(shadow_alpha)

    pad = blur_radius * 2 + max(abs(offset_x), abs(offset_y))

    out = Image.new(
        "RGBA",
        (img.width + pad * 2, img.height + pad * 2),
        (0, 0, 0, 0),
    )

    out.alpha_composite(shadow, (pad + offset_x, pad + offset_y))
    out.alpha_composite(img, (pad, pad))

    return crop_to_content(out)

def find_player_folder_id(player_folders, player_name):
    target = _norm(player_name)
    if not target:
        return None

    def base_norm(name):
        return _norm(re.sub(r"\s*\([^)]*\)\s*$", "", name))

    for f in player_folders:
        if base_norm(f["name"]) == target:
            return f["id"]

    for f in player_folders:
        if _norm(f["name"]) == target:
            return f["id"]

    for f in player_folders:
        fb = base_norm(f["name"])
        if fb.startswith(target) or target.startswith(fb) or target in fb:
            return f["id"]

    return None


def load_player_photo(drive, player_name, coach_priority=False):
    folders = list_children(drive, PLAYER_PHOTOS_ROOT_FOLDER_ID, only_folders=True)
    folder_id = find_player_folder_id(folders, player_name)

    if not folder_id:
        raise RuntimeError(f"No photo folder found for {player_name}")

    files = list_folder_files(drive, folder_id)
    priority = COACH_PHOTO_PRIORITY if coach_priority else NORMAL_PHOTO_PRIORITY

    selected = None

    for stem in priority:
        matches = [
            f for f in files
            if _norm(strip_extension(f["name"])) == _norm(stem)
        ]

        if matches:
            selected = matches[0]
            break

    if not selected:
        raise RuntimeError(f"No usable birthday photo found for {player_name}")

    raw = download_file_bytes(drive, selected["id"])
    img = load_image_from_bytes(raw, filename=selected["name"])
    img = remove_bg_birefnet_from_image(img)
    img = crop_to_content(img)

    w, h = img.size
    img = img.crop((0, 0, w, int(h * 0.50)))
    img = crop_to_content(img)
    img = fade_bottom(img, fade_frac=0.12)

    img = add_player_shadow(
        img,
        offset_x=28,
        offset_y=10,
        blur_radius=22,
        opacity=130,
    )

    img = green_bottom_blend(
        img,
        fade_frac=0.38,
        max_green=55,
        max_alpha_drop=55,
    )

    return img


# ============================================================
# NATIONALITY / FLAG
# ============================================================

def get_nationality(row, headers):
    for col in ("Nationality", "2nd Nationality"):
        idx = headers.get(_norm(col))
        if idx is not None and len(row) > idx and str(row[idx]).strip():
            return str(row[idx]).strip()
    return ""


def load_flag_for_nationality(drive, nationality):
    if not nationality:
        return None

    f = find_file_by_stem(drive, FLAGS_FOLDER_ID, nationality)
    if not f:
        print(f"  Warning: no flag found for {nationality}")
        return None

    raw = download_file_bytes(drive, f["id"])
    return load_image_from_bytes(raw, filename=f["name"])


# ============================================================
# FONT / DRAW
# ============================================================

def load_font_from_candidates(candidates, size):
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue

    return ImageFont.load_default()


def fit_font_width(draw, text, candidates, max_w, start_size, min_size=20, stroke_width=0):
    text = str(text)

    for size in range(start_size, min_size - 1, -2):
        font = load_font_from_candidates(candidates, size)
        bbox = draw.textbbox((0, 0), text, font=font, stroke_width=stroke_width)
        tw = bbox[2] - bbox[0]

        if tw <= max_w:
            return font

    return load_font_from_candidates(candidates, min_size)


def draw_text_shadow(draw, xy, text, font, fill, anchor=None, stroke_width=0, stroke_fill=BLACK):
    draw.text(
        xy,
        text,
        font=font,
        fill=fill,
        anchor=anchor,
        stroke_width=stroke_width,
        stroke_fill=stroke_fill,
    )


# ============================================================
# IMAGE BUILD
# ============================================================

def paste_flag(canvas, flag):
    if flag is None:
        return

    W, H = canvas.size

    flag = flag.copy().convert("RGBA")

    target_w = int(W * 0.50)
    scale = target_w / flag.width

    flag = flag.resize(
        (
            target_w,
            max(1, int(flag.height * scale)),
        ),
        Image.LANCZOS,
    )

    flag = flag.rotate(-7, expand=True, resample=Image.BICUBIC)

    w, h = flag.size

    mask = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(mask)

    poly = [
        (int(w * 0.02), int(h * 0.30)),
        (int(w * 0.18), int(h * 0.14)),
        (int(w * 0.48), int(h * 0.08)),
        (int(w * 0.78), int(h * 0.12)),
        (int(w * 0.98), int(h * 0.27)),
        (int(w * 0.92), int(h * 0.50)),
        (int(w * 0.98), int(h * 0.70)),
        (int(w * 0.70), int(h * 0.78)),
        (int(w * 0.40), int(h * 0.72)),
        (int(w * 0.12), int(h * 0.86)),
        (int(w * 0.00), int(h * 0.62)),
    ]

    d.polygon(poly, fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(4))

    original_alpha = flag.split()[3]
    mask = ImageChops.multiply(original_alpha, mask)
    flag.putalpha(mask)

    x = int(W * 0.025)
    y = int(H * 0.165)

    canvas.alpha_composite(flag, (x, y))


def paste_player(canvas, photo):
    W, H = canvas.size

    ph = photo.copy().convert("RGBA")

    target_h = int(H * 0.80)
    scale = target_h / ph.height

    ph = ph.resize(
        (
            max(1, int(ph.width * scale)),
            max(1, int(ph.height * scale)),
        ),
        Image.LANCZOS,
    )

    x = int(W * 0.035)
    y = H - ph.height + int(H * 0.020)

    canvas.alpha_composite(ph, (x, y))


def build_birthday_image(background, photo, flag, player_name, out_path):
    canvas = background.copy().convert("RGBA")

    W, H = canvas.size

    paste_flag(canvas, flag)

    draw = ImageDraw.Draw(canvas)

    first_name, last_name = split_display_name(player_name)

    first_text = first_name.upper()
    last_text = last_name

    first_left = int(W * 0.405)
    first_right = int(W * 0.965)

    last_left = int(W * 0.465)
    last_right = int(W * 0.965)

    first_font = fit_font_width(
        draw,
        first_text,
        FONT_FIRST_CANDIDATES,
        max_w=first_right - first_left,
        start_size=int(H * 0.088),
        min_size=42,
        stroke_width=3,
    )

    last_font = fit_font_width(
        draw,
        last_text,
        FONT_LAST_CANDIDATES,
        max_w=last_right - last_left,
        start_size=int(H * 0.082),
        min_size=30,
        stroke_width=1,
    )

    first_y = int(H * 0.165)

    first_bbox = draw.textbbox(
        (0, 0),
        first_text,
        font=first_font,
        stroke_width=3,
    )

    first_w = first_bbox[2] - first_bbox[0]
    first_x = first_right - first_w - first_bbox[0]

    draw_text_shadow(
        draw,
        (first_x, first_y),
        first_text,
        first_font,
        fill=GREEN,
        anchor="la",
        stroke_width=3,
        stroke_fill=(0, 70, 0, 255),
    )

    if last_text:
        last_bbox = draw.textbbox(
            (0, 0),
            last_text,
            font=last_font,
            stroke_width=1,
        )

        last_w = last_bbox[2] - last_bbox[0]
        last_x = last_right - last_w - last_bbox[0]

        first_drawn_bbox = draw.textbbox(
            (first_x, first_y),
            first_text,
            font=first_font,
            anchor="la",
            stroke_width=3,
        )

        last_y = first_drawn_bbox[3] - int(H * 0.005)

        draw_text_shadow(
            draw,
            (last_x, last_y),
            last_text,
            last_font,
            fill=(225, 225, 225, 235),
            anchor="la",
            stroke_width=1,
            stroke_fill=(0, 0, 0, 170),
        )

    paste_player(canvas, photo)

    canvas.convert("RGB").save(out_path, "PNG", quality=95)


def make_story_version(feed_img_path):
    feed = Image.open(feed_img_path).convert("RGB")

    bg = feed.copy()
    scale = max(STORY_W / bg.width, STORY_H / bg.height)
    bg = bg.resize((int(bg.width * scale), int(bg.height * scale)), Image.LANCZOS)

    left = (bg.width - STORY_W) // 2
    top = (bg.height - STORY_H) // 2
    bg = bg.crop((left, top, left + STORY_W, top + STORY_H))
    bg = bg.filter(ImageFilter.GaussianBlur(40))

    fg = feed.copy()
    fscale = min(STORY_W / fg.width, STORY_H / fg.height) * 0.92
    fg = fg.resize((int(fg.width * fscale), int(fg.height * fscale)), Image.LANCZOS)

    bg.paste(fg, ((STORY_W - fg.width) // 2, (STORY_H - fg.height) // 2))

    out = feed_img_path.replace(".png", "_story.png")
    bg.save(out, "PNG", quality=95)

    return out


# ============================================================
# PERSONAL INFO
# ============================================================

def get_destinations_for_row(row, headers):
    destinations = {}

    for dest, team_cols in TEAM_COLUMNS_BY_DEST.items():
        for col in team_cols:
            idx = headers.get(_norm(col))
            if idx is None or len(row) <= idx:
                continue

            value = clean_text(row[idx])
            if not value:
                continue

            destinations.setdefault(dest, {"coach_priority": False})

            if _norm(value) in COACH_MARKERS:
                destinations[dest]["coach_priority"] = True

    special_idx = headers.get(_norm("Special"))

    if special_idx is not None and len(row) > special_idx:
        raw_special = clean_text(row[special_idx])

        if raw_special:
            parts = [
                p.strip().lower()
                for p in re.split(r"[,;/|]+", raw_special)
                if p.strip()
            ]

            for part in parts:
                key = _norm(part)
                mapped = SPECIAL_DEST_MAP.get(key)

                if mapped:
                    destinations.setdefault(mapped, {"coach_priority": False})

    return destinations


def collect_today_birthdays(client):
    ss = client.open_by_key(PERSONAL_INFO_SS_ID)
    ws = ss.worksheet(PERSONAL_INFO_TAB)
    rows = ws.get_all_values()

    if not rows:
        return []

    header_row = rows[0]
    headers = {_norm(h): idx for idx, h in enumerate(header_row)}

    name_idx = headers.get(_norm("Name"))
    birth_idx = headers.get(_norm("Birth Date"))

    if name_idx is None:
        raise RuntimeError("Personal Info missing Name column")

    if birth_idx is None:
        raise RuntimeError("Personal Info missing Birth Date column")

    birthdays = []

    for row in rows[1:]:
        if len(row) <= max(name_idx, birth_idx):
            continue

        name = clean_text(row[name_idx])
        birth_date = clean_text(row[birth_idx])

        if not name or not is_birthday_today(birth_date):
            continue

        destinations = get_destinations_for_row(row, headers)

        if not destinations:
            continue

        nationality = get_nationality(row, headers)

        birthdays.append({
            "name": name,
            "birth_date": birth_date,
            "nationality": nationality,
            "destinations": destinations,
        })

    return birthdays


# ============================================================
# GITHUB RAW
# ============================================================

def github_raw_url(local_path):
    rel = local_path.replace("\\", "/")
    return GITHUB_REPO_RAW_BASE + rel


def wait_for_url(url, retries=8, delay=5):
    for _ in range(retries):
        try:
            r = requests.get(url, timeout=20)
            if r.status_code == 200:
                return True
        except Exception:
            pass

        time.sleep(delay)

    return False


# ============================================================
# META STORIES
# ============================================================

def _get_page_token(page_id, user_token):
    r = requests.get(
        "%s/me/accounts" % GRAPH,
        params={"access_token": user_token, "limit": 200},
    )
    r.raise_for_status()

    for p in r.json().get("data", []):
        if str(p.get("id")) == str(page_id):
            return p["access_token"]

    raise RuntimeError("Page %s not found in me/accounts" % page_id)


def _fb_page_photo(page_id, token, image_url, caption="", published=True):
    r = requests.post(
        "%s/%s/photos" % (GRAPH, page_id),
        data={
            "url": image_url,
            "caption": caption,
            "published": "true" if published else "false",
            "access_token": token,
        },
    )
    r.raise_for_status()
    return r.json()


def _fb_story(page_id, token, photo_id):
    r = requests.post(
        "%s/%s/photo_stories" % (GRAPH, page_id),
        data={
            "photo_id": photo_id,
            "access_token": token,
        },
    )
    r.raise_for_status()
    return r.json()


def _ig_story_post(ig_id, token, image_url):
    c = requests.post(
        "%s/%s/media" % (GRAPH, ig_id),
        data={
            "image_url": image_url,
            "media_type": "STORIES",
            "access_token": token,
        },
    )
    c.raise_for_status()

    creation_id = c.json()["id"]

    for _ in range(20):
        st = requests.get(
            "%s/%s" % (GRAPH, creation_id),
            params={"fields": "status_code", "access_token": token},
        )
        st.raise_for_status()

        code = st.json().get("status_code")

        if code == "FINISHED":
            break

        if code == "ERROR":
            raise RuntimeError("IG story container error: %s" % st.text)

        time.sleep(3)

    p = requests.post(
        "%s/%s/media_publish" % (GRAPH, ig_id),
        data={
            "creation_id": creation_id,
            "access_token": token,
        },
    )
    p.raise_for_status()
    return p.json()


def meta_retry(label, func, attempts=3, base_delay=5):
    last_err = None

    for attempt in range(1, attempts + 1):
        try:
            print(f"    [meta] {label}: attempt {attempt}/{attempts}")
            result = func()
            print(f"    [meta] {label}: OK")
            return result
        except Exception as e:
            last_err = e
            print(f"    [meta] {label}: FAILED attempt {attempt}/{attempts}: {e}")

            if attempt < attempts:
                time.sleep(base_delay * attempt)

    raise RuntimeError(f"{label} failed after {attempts} attempts: {last_err}")


def post_story_to_meta_for_dest(dest, story_url):
    config_file = META_CONFIG_BY_DEST[dest]
    cfg = load_meta_config(config_file)

    page_id = cfg["page_id"]
    ig_id = cfg["ig_user_id"]
    user_token = cfg["page_access_token"]

    token = meta_retry(
        "Page token",
        lambda: _get_page_token(page_id, user_token),
        attempts=3,
    )

    def fb_story_op():
        photo = _fb_page_photo(page_id, token, story_url, "", published=False)
        return _fb_story(page_id, token, photo["id"])

    meta_retry("FB story", fb_story_op, attempts=3)
    meta_retry("IG story", lambda: _ig_story_post(ig_id, user_token, story_url), attempts=3)


# ============================================================
# GENERATE / POST
# ============================================================

def generate_birthdays():
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    client = get_gspread_client()
    drive = get_drive_service()

    birthdays = collect_today_birthdays(client)

    if not birthdays:
        print("No birthdays today.")
        with open(MANIFEST_FILE, "w", encoding="utf-8") as f:
            json.dump([], f)
        return

    background = load_drive_image_by_stem(
        drive,
        ASSETS_FOLDER_ID,
        BACKGROUND_FILE_STEM,
    )

    background = background.resize((STORY_W, STORY_H), Image.LANCZOS)

    manifest = []

    for person in birthdays:
        name = person["name"]
        nationality = person.get("nationality", "")

        print(f"Birthday: {name}")

        flag = load_flag_for_nationality(drive, nationality)

        for dest, dest_info in person["destinations"].items():
            coach_priority = bool(dest_info.get("coach_priority"))

            photo = load_player_photo(
                drive,
                name,
                coach_priority=coach_priority,
            )

            safe_name = safe_filename(name)
            story_path = os.path.join(
                OUTPUT_DIR,
                f"birthday_{dest}_{safe_name}_story.png"
            )

            build_birthday_image(
                background=background,
                photo=photo,
                flag=flag,
                player_name=name,
                out_path=story_path,
            )

            manifest.append({
                "name": name,
                "dest": dest,
                "story_path": story_path,
            })

            print(f"  saved story {dest}: {story_path}")

    with open(MANIFEST_FILE, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    print(f"Generation complete. Stories ready: {len(manifest)}")


def post_birthdays():
    if not os.path.exists(MANIFEST_FILE):
        raise RuntimeError(f"Manifest not found: {MANIFEST_FILE}")

    with open(MANIFEST_FILE, "r", encoding="utf-8") as f:
        manifest = json.load(f)

    if not manifest:
        print("Nothing to post.")
        return

    for item in manifest:
        dest = item["dest"]
        name = item["name"]
        story_path = item["story_path"]

        if not os.path.exists(story_path):
            raise RuntimeError(f"Missing story image: {story_path}")

        story_url = github_raw_url(story_path)

        if not wait_for_url(story_url):
            raise RuntimeError(f"Story URL not available: {story_url}")

        print(f"Posting birthday story for {name} to {dest}")
        post_story_to_meta_for_dest(dest, story_url)

        for p in (item.get("story_path"),):
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except Exception as e:
                    print(f"Could not remove {p}: {e}")

    try:
        os.remove(MANIFEST_FILE)
    except Exception:
        pass

    print("Posting complete.")


# ============================================================
# ENTRYPOINT
# ============================================================

GENERATE_ONLY = "--generate-only" in sys.argv
POST_ONLY = "--post-only" in sys.argv

if not GENERATE_ONLY and not POST_ONLY:
    print("ERROR: pass either --generate-only or --post-only.")
    sys.exit(1)

if __name__ == "__main__":
    if GENERATE_ONLY:
        generate_birthdays()
    elif POST_ONLY:
        post_birthdays()
