import asyncio
import csv
import json
import os
import threading

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from .. import models, schemas, database

try:
    import pandas as pd  # noqa: F401
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity

    HAS_SKLEARN = True
except Exception:
    HAS_SKLEARN = False

router = APIRouter(prefix="/chat", tags=["chat"])

csv_path = os.path.join(os.path.dirname(__file__), "..", "faq.csv")
faq_lock = threading.Lock()

vectorizer = None
tfidf_matrix = None

NO_MATCH_REPLY = (
    "I'm not sure about that. Please ask about the QR check-in process, "
    "location tracking, or your dashboard!"
)

HEADER = ["question", "answer"]


def _read_rows():
    """Read the FAQ file as a list of {question, answer} dicts."""
    if not os.path.exists(csv_path):
        with open(csv_path, mode="w", encoding="utf-8", newline="") as handle:
            csv.writer(handle).writerow(HEADER)
        return []

    rows = []
    try:
        with open(csv_path, mode="r", encoding="utf-8", newline="") as handle:
            for row in csv.reader(handle):
                if len(row) < 2:
                    continue
                question, answer = row[0].strip(), row[1].strip()
                if not question or question.lower() == "question":
                    continue
                rows.append({"question": question, "answer": answer})
    except Exception as error:
        print(f"Error reading FAQ: {error}")
    return rows


def _write_rows(rows):
    with open(csv_path, mode="w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(HEADER)
        for row in rows:
            writer.writerow([row["question"], row["answer"]])


def _build_index():
    """Build the TF-IDF index when scikit-learn is installed. Optional only."""
    global vectorizer, tfidf_matrix
    if not HAS_SKLEARN:
        vectorizer = None
        tfidf_matrix = None
        return
    rows = _read_rows()
    if not rows:
        vectorizer = None
        tfidf_matrix = None
        return
    try:
        vectorizer = TfidfVectorizer()
        tfidf_matrix = vectorizer.fit_transform([row["question"] for row in rows])
    except Exception as error:
        print(f"Error building FAQ index: {error}")
        vectorizer = None
        tfidf_matrix = None


_build_index()


def _score_by_overlap(query, questions):
    """Word-overlap similarity, used when scikit-learn is not installed."""
    query_words = set(query.lower().replace("?", "").split())
    best_index, best_score = -1, 0
    for index, question in enumerate(questions):
        words = set(question.lower().replace("?", "").split())
        score = len(query_words & words)
        if score > best_score:
            best_index, best_score = index, score
    return best_index, best_score, 1


def get_answer(query: str) -> str:
    with faq_lock:
        rows = _read_rows()
        if not rows:
            return NO_MATCH_REPLY

        questions = [row["question"] for row in rows]

        if HAS_SKLEARN and vectorizer is not None and tfidf_matrix is not None:
            try:
                similarities = cosine_similarity(vectorizer.transform([query]), tfidf_matrix).flatten()
                best_index = int(similarities.argmax())
                if similarities[best_index] > 0.15:
                    return rows[best_index]["answer"]
                return NO_MATCH_REPLY
            except Exception:
                pass

        best_index, best_score, threshold = _score_by_overlap(query, questions)
        if best_index >= 0 and best_score >= threshold:
            return rows[best_index]["answer"]
        return NO_MATCH_REPLY


def _reload():
    _build_index()


@router.get("/faq", response_model=list[schemas.FAQItem])
def get_faqs():
    with faq_lock:
        return [
            schemas.FAQItem(id=index, question=row["question"], answer=row["answer"])
            for index, row in enumerate(_read_rows())
        ]


@router.post("/faq", response_model=list[schemas.FAQItem])
def create_faq(item: schemas.FAQItem):
    question, answer = item.question.strip(), item.answer.strip()
    if not question or not answer:
        raise HTTPException(status_code=400, detail="Question and answer are required")
    with faq_lock:
        rows = _read_rows()
        rows.append({"question": question, "answer": answer})
        _write_rows(rows)
    _reload()
    return get_faqs()


@router.put("/faq/{idx}", response_model=list[schemas.FAQItem])
def update_faq(idx: int, item: schemas.FAQItem):
    question, answer = item.question.strip(), item.answer.strip()
    if not question or not answer:
        raise HTTPException(status_code=400, detail="Question and answer are required")
    with faq_lock:
        rows = _read_rows()
        if idx < 0 or idx >= len(rows):
            raise HTTPException(status_code=404, detail="FAQ item not found")
        rows[idx] = {"question": question, "answer": answer}
        _write_rows(rows)
    _reload()
    return get_faqs()


@router.delete("/faq/{idx}", response_model=list[schemas.FAQItem])
def delete_faq(idx: int):
    with faq_lock:
        rows = _read_rows()
        if idx < 0 or idx >= len(rows):
            raise HTTPException(status_code=404, detail="FAQ item not found")
        del rows[idx]
        _write_rows(rows)
    _reload()
    return get_faqs()


@router.post("/stream")
async def stream_message(chat: schemas.ChatMessage, db: Session = Depends(database.get_db)):
    """SSE endpoint — streams the answer from the FAQ assistant."""
    db.add(
        models.ChatLog(
            session_id=chat.session_id,
            user_email=chat.user_email,
            message=chat.message,
            is_bot=0,
        )
    )
    db.commit()

    bot_response = get_answer(chat.message)

    async def generate():
        for word in bot_response.split(" "):
            yield f"data: {json.dumps({'token': word + ' '})}\n\n"
            await asyncio.sleep(0.02)
        yield "data: [DONE]\n\n"

        try:
            db.add(
                models.ChatLog(
                    session_id=chat.session_id,
                    user_email=chat.user_email,
                    message=bot_response,
                    is_bot=1,
                )
            )
            db.commit()
        except Exception:
            pass

    return StreamingResponse(generate(), media_type="text/event-stream")


@router.post("/", response_model=schemas.ChatResponse)
def send_message(chat: schemas.ChatMessage, db: Session = Depends(database.get_db)):
    db.add(
        models.ChatLog(
            session_id=chat.session_id,
            user_email=chat.user_email,
            message=chat.message,
            is_bot=0,
        )
    )
    db.commit()

    bot_response = get_answer(chat.message)

    db.add(
        models.ChatLog(
            session_id=chat.session_id,
            user_email=chat.user_email,
            message=bot_response,
            is_bot=1,
        )
    )
    db.commit()

    return schemas.ChatResponse(response=bot_response)
