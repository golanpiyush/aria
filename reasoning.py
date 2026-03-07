import os
import time
from dotenv import load_dotenv

# Load .env explicitly relative to this file's location
load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), ".env"))
# ─── Multi-key Groq Manager ───────────────────────────────────────────────────

class GroqKeyManager:
    """
    Rotates through multiple Groq API keys.
    Tracks rate limit hits and cooldowns per key.
    Falls back gracefully so ARIA never breaks.
    """

    def __init__(self):
        self.keys = []
        self._load_keys()

        # Per-key state:
        # {key: {"hits": int, "cooldown_until": float, "total_calls": int}}
        self.state = {
            k: {"hits": 0, "cooldown_until": 0.0, "total_calls": 0}
            for k in self.keys
        }

        self._current_idx = 0

    # ------------------------------------------------------------------
    # Load keys from environment
    # ------------------------------------------------------------------
    def _load_keys(self):
        keys = []

        # Primary
        k = os.environ.get("GROQ_API_KEY", "").strip()
        if k:
            keys.append(k)

        # Legacy fallback
        k = os.environ.get("GROQ_API_KEY_FALLBACK", "").strip()
        if k and k not in keys:
            keys.append(k)

        # Numbered: GROQ_API_KEY_0 through GROQ_API_KEY_9
        for i in range(0, 10):
            k = os.environ.get(f"GROQ_API_KEY_{i}", "").strip()
            if k and k not in keys:
                keys.append(k)

        self.keys = keys
        print(f"[Groq] Loaded {len(keys)} API key(s)")

    # ------------------------------------------------------------------
    # Get available key
    # ------------------------------------------------------------------
    def get_available_key(self) -> str | None:
        """
        Return next available key that isn't in cooldown.
        If all are cooling down, return the soonest-expiring key
        so the system never stalls.
        """
        if not self.keys:
            return None

        now = time.time()

        best_key = None
        best_time = float("inf")

        for _ in range(len(self.keys)):
            idx = self._current_idx % len(self.keys)
            key = self.keys[idx]
            state = self.state[key]

            cooldown_until = state["cooldown_until"]

            # Available immediately
            if cooldown_until <= now:
                self._current_idx += 1
                return key

            # Track earliest cooldown fallback
            if cooldown_until < best_time:
                best_time = cooldown_until
                best_key = key

            self._current_idx += 1

        # All keys cooling → return the soonest one
        return best_key

    # ------------------------------------------------------------------
    # Rate-limit handling
    # ------------------------------------------------------------------
    def mark_rate_limited(self, key: str, retry_after: float = 60.0):
        """
        Called when a key receives HTTP 429.
        Places the key into cooldown and rotates to the next one.
        """
        if key not in self.state:
            return

        self.state[key]["hits"] += 1
        self.state[key]["cooldown_until"] = time.time() + retry_after
        self._current_idx += 1

        hits = self.state[key]["hits"]

        print(
            f"[Groq] Key ...{key[-8:]} rate limited "
            f"(hit #{hits}) | Cooldown {retry_after:.0f}s"
        )

    # ------------------------------------------------------------------
    # Success tracking
    # ------------------------------------------------------------------
    def mark_success(self, key: str):
        if key in self.state:
            self.state[key]["total_calls"] += 1

    # ------------------------------------------------------------------
    # Status dump (debug / monitoring)
    # ------------------------------------------------------------------
    def status(self) -> dict:
        now = time.time()

        return {
            f"key_{i+1}": {
                "last8": k[-8:],
                "total_calls": self.state[k]["total_calls"],
                "rate_limit_hits": self.state[k]["hits"],
                "cooling_down": self.state[k]["cooldown_until"] > now,
                "cooldown_left_s": max(
                    0,
                    self.state[k]["cooldown_until"] - now,
                ),
            }
            for i, k in enumerate(self.keys)
            if k in self.state
        }

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @property
    def has_keys(self) -> bool:
        return len(self.keys) > 0