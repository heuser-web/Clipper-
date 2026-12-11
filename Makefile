# ClipForge — one-command entry points.  `make help`
SHELL := /bin/bash
.DEFAULT_GOAL := help

URL     ?=
RIGHTS  ?=
PROOF   ?=
COUNT   ?= 10
PRESET  ?= bold-pop
FIXTURE := tests/fixtures/kende_interview_90s.mp4

.PHONY: dev help setup doctor test test-slow fixture test-e2e test-all lint fmt run demo clean-data scout scout-daily scout-stop face-model earnings

help: ## Show targets
	@grep -E '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

setup: ## Install Python deps (uv), create .env, check system deps
	@command -v uv >/dev/null || { echo "uv not found: curl -LsSf https://astral.sh/uv/install.sh | sh"; exit 1; }
	uv sync
	@test -f .env || { cp .env.example .env; echo "created .env (add OPENAI_API_KEY)"; }
	-uv run clipforge doctor

dev: ## Dashboard + API at http://127.0.0.1:5173
	npm run dev

doctor: ## Check ffmpeg/libass/encoders/whisper/API key
	uv run clipforge doctor

test: ## Fast unit + integration tests (no ffmpeg, no network)
	uv run pytest

test-slow: ## Real Whisper (tiny) on synthetic speech — downloads ~75 MB once
	uv run pytest -m slow

fixture: ## Fetch the Creative Commons test video excerpt (needs ffmpeg)
	uv run python scripts/fetch_fixture.py

test-e2e: fixture ## Full M1 pipeline on the CC fixture (needs ffmpeg)
	uv run pytest -m e2e

test-all: fixture ## Everything
	uv run pytest -m ""

lint: ## Ruff lint + format check
	uv run ruff check src tests scripts
	uv run ruff format --check src tests scripts

fmt: ## Auto-format
	uv run ruff check --fix src tests scripts
	uv run ruff format src tests scripts

run: ## make run URL="https://youtu.be/..." RIGHTS=creator_campaign PROOF="https://..." [COUNT=10 PRESET=bold-pop]
	@test -n "$(URL)" || { echo 'usage: make run URL="..." RIGHTS=owned|licensed|creator_campaign|permission_granted [PROOF=...]'; exit 2; }
	uv run clipforge run "$(URL)" --rights "$(RIGHTS)" $(if $(PROOF),--proof "$(PROOF)") --count $(COUNT) --preset $(PRESET)

FACE_MODEL := assets/models/face_detection_yunet_2023mar.onnx
FACE_MODEL_URL := https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx

face-model: ## Download OpenCV's YuNet face detector (~230 KB, MIT) for face-tracked crops
	@mkdir -p assets/models
	@test -s $(FACE_MODEL) && echo "already have $(FACE_MODEL)" || { \
	  curl -fL --retry 3 -o $(FACE_MODEL).tmp "$(FACE_MODEL_URL)" && mv $(FACE_MODEL).tmp $(FACE_MODEL) && echo "saved $(FACE_MODEL)"; }
	uv run python -c "import cv2; cv2.FaceDetectorYN.create('$(FACE_MODEL)', '', (320, 320)); print('face model loads in OpenCV', cv2.__version__)"

earnings: ## Views and payouts you've logged, and your measured reach factor
	uv run clipforge earnings

scout: ## Rank today's paid clipping campaigns -> data/scout/latest.md
	uv run clipforge scout

scout-daily: ## Run the scout every day (make scout-daily AT=08:30)
	uv run clipforge scout-schedule --at $(or $(AT),08:30)

scout-stop: ## Stop the daily scout
	uv run clipforge scout-schedule --remove

demo: fixture ## Offline demo on the CC fixture (heuristic scorer, no API key)
	uv run clipforge run --file $(FIXTURE) --rights licensed \
	  --proof https://creativecommons.org/licenses/by/3.0 --creator ImaginingtheInternet \
	  --original-url "https://commons.wikimedia.org/wiki/File:Internet_Hall_of_Fame_2014_Michael_Kende_interview.webm" \
	  --scorer heuristic --whisper-model tiny --min 15 --max 40 --count 3

clean-data: ## Delete all downloaded sources and rendered clips (asks first)
	@read -p "Delete ./data (all sources, transcripts, clips)? [y/N] " a; [ "$$a" = y ] && rm -rf data && echo deleted || echo kept
