"""AI-Assisted Damage Assessment Pipeline (OpenCV Preprocessing + Pluggable Classifier + Human Review).

IMPORTANT DESIGN PRINCIPLE:
- This module provides image quality validation, preprocessing, and pluggable damage classification.
- If a fine-tuned ONNX damage model is configured (AI_DAMAGE_MODE=onnx & AI_DAMAGE_MODEL_PATH), it runs ONNX inference.
- Otherwise, in `local_cv` mode, it performs transparent OpenCV structural/color/edge heuristic inspection
  and explicitly marks its output as assistive local CV analysis with conservative confidence & uncertainty scores.
- In `demo` mode, outputs are explicitly labeled as `demo`.
- AI assessment is strictly assistive and NEVER automatically rejects or approves a warranty claim.
"""
from abc import ABC, abstractmethod
import json
import os
import cv2
import numpy as np
from flask import current_app
from .. import db
from ..models import DAMAGE_CATEGORIES, DamageAssessment, utcnow
from .security import audit
from .uploads import resolve_private_path

MIN_DIM = 100
TARGET_MAX_EDGE = 640


def validate_and_preprocess_image(image_path):
    """Load, validate quality, resize and normalize an uploaded damage photograph.

    Returns dict with resized RGB float array, grayscale, sharpness, brightness, quality_score, quality_passed, quality_notes.
    Raises ValueError if file is missing, unreadable, corrupted, or below minimum resolution.
    """
    if not image_path or not os.path.exists(image_path):
        raise ValueError("Damage image file could not be found.")
    img = cv2.imread(image_path)
    if img is None:
        raise ValueError("Invalid or unreadable image file.")

    h, w = img.shape[:2]
    if h < MIN_DIM or w < MIN_DIM:
        raise ValueError(f"Image resolution ({w}x{h}) is too small; minimum is {MIN_DIM}x{MIN_DIM}px.")

    scale = TARGET_MAX_EDGE / max(h, w)
    if scale < 1.0:
        resized = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    else:
        resized = img.copy()

    gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
    lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    brightness = float(gray.mean())
    contrast = float(gray.std())

    notes = []
    score = 1.0
    if lap_var < 25.0:
        score -= 0.45
        notes.append("Image appears blurry (low edge sharpness).")
    if brightness < 35.0:
        score -= 0.30
        notes.append("Image is underexposed / too dark.")
    elif brightness > 235.0:
        score -= 0.25
        notes.append("Image is overexposed / washed out.")
    if contrast < 12.0:
        score -= 0.20
        notes.append("Very low image contrast.")

    score = round(max(0.05, min(1.0, score)), 3)
    passed = score >= 0.45
    if not notes:
        notes.append(f"Quality OK ({w}x{h}, sharpness={lap_var:.1f}, brightness={brightness:.1f}).")

    rgb_norm = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
    return {
        "bgr": resized,
        "gray": gray,
        "rgb_norm": rgb_norm,
        "width": w,
        "height": h,
        "sharpness": lap_var,
        "brightness": brightness,
        "contrast": contrast,
        "quality_score": score,
        "quality_passed": passed,
        "quality_notes": " ".join(notes)[:250],
    }


class DamageClassifierBackend(ABC):
    model_name = "BaseBackend"
    model_version = "1.0"
    execution_mode = "local_cv"

    @abstractmethod
    def predict(self, prep):
        """Return dict: predicted_category, confidence_score, scores_dict, summary."""


class LocalCVDamageInspector(DamageClassifierBackend):
    """Transparent local OpenCV computer-vision heuristic inspector (non-ML fallback)."""

    model_name = "OpenCV-Structural-Inspector"
    model_version = "1.0.0-cv"
    execution_mode = "local_cv"

    def predict(self, prep):
        bgr = prep["bgr"]
        gray = prep["gray"]
        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        h, w = gray.shape
        area = float(h * w)

        edges = cv2.Canny(gray, 60, 160)
        edge_density = float(np.count_nonzero(edges)) / area

        lines = cv2.HoughLinesP(edges, 1, np.pi / 180, threshold=45, minLineLength=max(20, min(h, w) // 8), maxLineGap=6)
        long_lines = len(lines) if lines is not None else 0

        # Rust/corrosion hue range (orange-brown) & liquid/water tint/specular spots
        rust_mask = cv2.inRange(hsv, (5, 70, 40), (22, 255, 220))
        rust_ratio = float(np.count_nonzero(rust_mask)) / area

        blue_tint = cv2.inRange(hsv, (95, 50, 50), (130, 255, 255))
        water_ratio = float(np.count_nonzero(blue_tint)) / area

        # Dark localized regions (dents / broken voids)
        _, dark_thresh = cv2.threshold(gray, 45, 255, cv2.THRESH_BINARY_INV)
        contours, _ = cv2.findContours(dark_thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        big_dark = sum(1 for c in contours if cv2.contourArea(c) > area * 0.015)

        scores = {
            "Cracked Screen": round(min(0.85, 0.15 + long_lines * 0.045 + edge_density * 1.4), 3),
            "Scratches": round(min(0.80, 0.18 + edge_density * 2.1), 3),
            "Physical Dents": round(min(0.75, 0.15 + big_dark * 0.14 + prep["contrast"] / 200.0), 3),
            "Broken Components": round(min(0.75, 0.14 + big_dark * 0.12 + long_lines * 0.02), 3),
            "Visible Corrosion": round(min(0.85, 0.10 + rust_ratio * 3.5), 3),
            "Possible Water Damage Indicator": round(min(0.80, 0.10 + water_ratio * 2.8), 3),
            "Other Visible Damage": 0.30,
            "No Visible Damage": round(max(0.10, 0.65 - edge_density * 3.0 - big_dark * 0.12), 3),
        }

        if not prep["quality_passed"]:
            # Low-quality images yield intentionally low confidence & high uncertainty
            for k in scores:
                scores[k] = round(scores[k] * 0.55, 3)

        best_cat = max(scores, key=scores.get)
        conf = round(float(scores[best_cat]), 3)
        # Keep local CV confidence capped conservatively (max 0.78) so human review is always highlighted
        conf = min(conf, 0.78)
        uncertainty = round(1.0 - conf, 3)
        summary = (
            f"Assistive local OpenCV analysis ({self.model_version}): top indicator '{best_cat}' "
            f"(confidence {conf:.0%}, uncertainty {uncertainty:.0%}). "
            f"Human technician verification is required before any claim decision."
        )
        return {
            "predicted_category": best_cat,
            "confidence_score": conf,
            "uncertainty_score": uncertainty,
            "scores": scores,
            "summary": summary,
        }


class OnnxDamageClassifierBackend(DamageClassifierBackend):
    """ONNX Runtime vision model backend for fine-tuned damage classifiers."""

    model_name = "ONNX-Damage-Classifier"
    model_version = "1.0.0-onnx"
    execution_mode = "onnx"

    def __init__(self, model_path):
        import onnxruntime as ort
        self.session = ort.InferenceSession(model_path, providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name

    def predict(self, prep):
        img = cv2.resize(prep["rgb_norm"], (224, 224))
        tensor = np.transpose(img, (2, 0, 1))[None, ...].astype(np.float32)
        logits = self.session.run(None, {self.input_name: tensor})[0][0]
        exp = np.exp(logits - np.max(logits))
        probs = exp / exp.sum()
        labels = DAMAGE_CATEGORIES[: len(probs)]
        scores = {lbl: round(float(p), 3) for lbl, p in zip(labels, probs)}
        best = max(scores, key=scores.get)
        conf = scores[best]
        return {
            "predicted_category": best,
            "confidence_score": conf,
            "uncertainty_score": round(1.0 - conf, 3),
            "scores": scores,
            "summary": f"ONNX classifier prediction '{best}' (confidence {conf:.0%}). Human review required.",
        }


class DemoDamageClassifierBackend(DamageClassifierBackend):
    """Explicitly labeled demo backend for local walkthroughs without ML weights."""

    model_name = "Demo-Damage-Simulator"
    model_version = "demo-1.0"
    execution_mode = "demo"

    def predict(self, prep):
        scores = {c: 0.12 for c in DAMAGE_CATEGORIES}
        scores["Cracked Screen"] = 0.62
        return {
            "predicted_category": "Cracked Screen",
            "confidence_score": 0.62,
            "uncertainty_score": 0.38,
            "scores": scores,
            "summary": "DEMO MODE RESULT (non-production): Simulated damage classification for UI verification.",
        }


def get_damage_backend():
    mode = (current_app.config.get("AI_DAMAGE_MODE") or "local_cv").lower()
    model_path = current_app.config.get("AI_DAMAGE_MODEL_PATH") or ""
    if mode == "onnx" and model_path and os.path.exists(model_path):
        try:
            return OnnxDamageClassifierBackend(model_path)
        except Exception:
            pass
    if mode == "demo":
        return DemoDamageClassifierBackend()
    return LocalCVDamageInspector()


def assess_claim_image(claim, image_file_rel, actor_id=None, claim_document_id=None):
    """Run OpenCV preprocessing & damage classification on a claim photograph and store result."""
    full_path = resolve_private_path(image_file_rel)
    backend = get_damage_backend()

    assessment = DamageAssessment(
        claim_id=claim.id,
        claim_document_id=claim_document_id,
        item_id=claim.item_id,
        company_id=claim.company_id,
        image_file=image_file_rel,
        model_name=backend.model_name,
        model_version=backend.model_version,
        execution_mode=backend.execution_mode,
        status="pending",
    )
    db.session.add(assessment)
    db.session.flush()

    try:
        prep = validate_and_preprocess_image(full_path)
        res = backend.predict(prep)
        assessment.image_quality_score = prep["quality_score"]
        assessment.quality_passed = prep["quality_passed"]
        assessment.quality_notes = prep["quality_notes"]
        assessment.predicted_category = res["predicted_category"]
        assessment.confidence_score = res["confidence_score"]
        assessment.uncertainty_score = res["uncertainty_score"]
        assessment.scores_json = json.dumps(res["scores"])
        assessment.summary = res["summary"]
        assessment.status = "completed"
    except ValueError as e:
        assessment.status = "failed"
        assessment.error_message = str(e)[:250]
        assessment.quality_passed = False
        assessment.quality_notes = str(e)[:250]
        assessment.summary = f"Assessment failed: {e}"
    except Exception as e:
        assessment.status = "failed"
        assessment.error_message = str(e)[:250]
        assessment.summary = "Assessment failed due to unexpected image processing error."

    db.session.commit()
    if actor_id:
        audit(
            "damage_assessment",
            f"Claim {claim.ref}: {assessment.status} ({assessment.predicted_category})",
            actor_id,
            claim.company_id,
            "damage_assessment",
            assessment.id,
        )
    return assessment


def submit_human_review(assessment, reviewer, final_category, notes=""):
    """Allow authorized technician/reviewer to override/confirm AI assessment."""
    if final_category not in DAMAGE_CATEGORIES:
        raise ValueError("Invalid damage category selected.")
    assessment.reviewer_id = reviewer.id
    assessment.reviewer_category = final_category
    assessment.reviewer_notes = (notes or "").strip()
    assessment.reviewed_at = utcnow()
    assessment.status = "reviewed"
    db.session.commit()
    audit(
        "damage_assessment_reviewed",
        f"Assessment #{assessment.id} confirmed as {final_category}",
        reviewer.id,
        assessment.company_id,
        "damage_assessment",
        assessment.id,
    )
    return assessment
