"""The editor's session state: the conversation's global truth.

Only the editor (and the chat engine and web app around it) reads and writes these keys.
Specialists never see them: what a specialist needs travels in its request, and what it
did comes back in its result (`contracts.py`, the only code that maps between the two).
"""

UPLOADS_DIR = "uploads_dir"  # Where this conversation's media lives.
WORKSPACE = "workspace"  # Normalised clips etc. for this conversation.
BRIEF = "brief_text"
SKILL = "skill_text"
DRAFT_NAME = "draft_name"
FOOTAGE = "footage"  # JSON list of ClipInventory, set by analyse_footage.
DRAFT_ID = "draft_id"
DRAFT_SUMMARY = "draft_summary"  # JSON of the latest timeline.
POST_CAPTION = "post_caption"
SAVED_PATH = "saved_path"
