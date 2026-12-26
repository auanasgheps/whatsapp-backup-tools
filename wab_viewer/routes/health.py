"""Liveness health-check endpoint for Docker and reverse-proxy probes."""

from __future__ import annotations

from flask import Blueprint, jsonify

bp = Blueprint("health", __name__)


@bp.route("/api/health")
def api_health():
    return jsonify({"status": "ok"})
