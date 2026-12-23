import hashlib, io, re, shutil, unicodedata, zipfile
from datetime import date
from pathlib import Path

import fitz  # PyMuPDF
import pytesseract
import streamlit as st
from PIL import Image

CUSTOMERS = Path(__file__).parent / "customers.txt"
TYPES = ["Invoice", "Delivery Note", "Packing List", "Shipping Note", "CMR"]
SKIP = "Παράλειψη"
PATTERNS = {
    "Invoice": r"INVOICE|ΤΙΜΟΛΟΓΙΟ",
    "Delivery Note": r"DELIVERY\s*NOTE|ΔΕΛΤΙΟ\s*ΑΠΟΣΤΟΛΗΣ",
    "Packing List": r"PACKING\s*LIST|ΛΙΣΤΑ\s*ΣΥΣΚΕΥΑΣΙΑΣ",
    "Shipping Note": r"SHIPPING\s*NOTE",
    "CMR": r"\bCMR\b|CONSIGNMENT\s*NOTE|LETTRE\s*DE\s*VOITURE",
}
DATE = r"(\d{1,2})[/.\-](\d{1,2})[/.\-](20\d\d)"

# Windows: αν το Tesseract δεν είναι στο PATH
WIN = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
if not shutil.which("tesseract") and WIN.exists():
    pytesseract.pytesseract.tesseract_cmd = str(WIN)


def norm(text):
    """Κεφαλαία χωρίς τόνους."""
    return "".join(c for c in unicodedata.normalize("NFD", text.upper())
                   if not unicodedata.combining(c))


@st.cache_data(show_spinner=False)
def ocr(data):
    texts = []
    for page in fitz.open(stream=data, filetype="pdf"):
        pix = page.get_pixmap(dpi=220)
        img = Image.open(io.BytesIO(pix.tobytes("png")))
        text = norm(pytesseract.image_to_string(img, lang="ell+eng"))
        # το υποσέλιδο του timologio γράφει "invoice" και στα δελτία αποστολής
        texts.append("\n".join(l for l in text.splitlines()
                               if "RESPONSIBILITY" not in l and "EXCLUSIVELY" not in l))
    return texts


def classify(text):
    """Κερδίζει ο τίτλος που εμφανίζεται πιο ψηλά στη σελίδα."""
    hits = [(m.start(), t) for t, p in PATTERNS.items() if (m := re.search(p, text))]
    return min(hits)[1] if hits else None


def find_customer(texts, lines):
    full = "\n".join(texts)
    scores = {}
    for line in lines:
        name, _, aliases = line.partition("=")
        words = [name] + aliases.split(",")
        scores[name.strip()] = sum(
            len(re.findall(rf"\b{re.escape(norm(w.strip()))}\b", full))
            for w in words if w.strip())
    best = max(scores, key=scores.get, default="")
    return best if scores.get(best) else ""


def find_date(texts, types):
    """Ημερομηνία αποστολής: Dispatch Date, μετά Packing List, μετά οποιαδήποτε."""
    dispatch = r"(?:DISPATCH\s*DATE|ΗΜ[^\n]{0,15}ΑΠΟΣΤΟΛΗΣ)[\s\S]{0,120}?" + DATE
    tries = [(t, dispatch) for t in texts]
    tries += [(t, DATE) for t, k in zip(texts, types) if k == "Packing List"]
    tries += [(t, DATE) for t in texts]
    for text, pattern in tries:
        if m := re.search(pattern, text):
            d, mo, y = map(int, m.groups())
            try:
                return date(y, mo, d)
            except ValueError:
                pass
    return None


st.set_page_config(page_title="Διαχωρισμός εγγράφων", layout="wide")
st.title("📄 Διαχωρισμός εγγράφων αποστολής")

saved = CUSTOMERS.read_text(encoding="utf-8") if CUSTOMERS.exists() else ""
names = st.sidebar.text_area("Πελάτες (ένας ανά γραμμή, προαιρετικά: Όνομα = ALIAS1, ALIAS2)",
                             saved, height=260)
if st.sidebar.button("Αποθήκευση πελατών"):
    CUSTOMERS.write_text(names, encoding="utf-8")

upload = st.file_uploader("Ανέβασε το σκαναρισμένο PDF", type="pdf")
if not upload:
    st.stop()
data = upload.getvalue()
uid = hashlib.md5(data).hexdigest()

try:
    with st.spinner("Διαβάζω τις σελίδες..."):
        texts = ocr(data)
except pytesseract.TesseractError as e:
    st.error(f"Σφάλμα OCR (λείπουν τα ελληνικά του Tesseract;): {e}")
    st.stop()
except pytesseract.TesseractNotFoundError:
    st.error("Δεν βρέθηκε το Tesseract. Εγκατάστησέ το πρώτα.")
    st.stop()

doc = fitz.open(stream=data, filetype="pdf")
types = [classify(t) for t in texts]

left, right = st.columns(2)
customer = left.text_input("Πελάτης", find_customer(texts, names.splitlines()), key=f"c{uid}")
day = right.date_input("Ημερομηνία αποστολής", find_date(texts, types),
                       format="DD/MM/YYYY", key=f"d{uid}")

options = TYPES + [SKIP]
groups = {}
cols = st.columns(4)
for i, page in enumerate(doc):
    with cols[i % 4]:
        st.image(page.get_pixmap(dpi=50).tobytes("png"))
        choice = st.selectbox(f"Σελίδα {i + 1}", options,
                              index=options.index(types[i]) if types[i] else None,
                              placeholder="Διάλεξε τύπο", key=f"p{uid}{i}")
        groups.setdefault(choice, []).append(i)

customer = re.sub(r'[\\/:*?"<>|]', "", customer).strip(" .")
if None in groups or not customer or not day:
    st.info("Συμπλήρωσε πελάτη, ημερομηνία και τύπο σε όλες τις σελίδες.")
    st.stop()

folder = f"{day:%Y %m %d} {customer}"
files = {f"{t} {customer} {day:%d_%m_%Y}.pdf": groups[t] for t in TYPES if t in groups}
st.code("\n".join([folder] + [f"   {f}" for f in files]), language=None)

buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as z:
    for name, pages in files.items():
        out = fitz.open()
        for i in pages:
            out.insert_pdf(doc, from_page=i, to_page=i)
        z.writestr(f"{folder}/{name}", out.tobytes(garbage=3, deflate=True))
        out.close()
st.download_button("⬇️ Λήψη ZIP", buf.getvalue(), f"{folder}.zip", "application/zip",
                   type="primary", disabled=not files)
