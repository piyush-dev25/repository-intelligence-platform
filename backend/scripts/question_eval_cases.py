"""Fixed questions about the habit tracker, for `try_question --eval`.

They measure how well questions are understood. Don't tune the prompt just to
fit them: then the score says nothing about other questions anymore.
"""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class EvalCase:
    question: str
    intent: str
    files: tuple[str, ...] = ()
    history: list[dict] = field(default_factory=list)
    note: str = ""


# Shorthand for one earlier question and its answer.
def asked(question: str, answer: str) -> list[dict]:
    return [{"role": "user", "content": question}, {"role": "assistant", "content": answer}]


AUTH_MIDDLEWARE = "server/middleware/authMiddleware.js"

CASES = [
    EvalCase("How is the backend organized?", "architecture"),
    EvalCase("Give me an overview of how the client and the server fit together.", "architecture"),
    EvalCase("Where is a habit marked as done?", "search"),
    EvalCase("How are passwords hashed when someone signs up?", "search"),
    EvalCase("How does authMiddleware.js check the token?", "search", (AUTH_MIDDLEWARE,)),
    EvalCase("Which files use authMiddleware?", "dependency", (AUTH_MIDDLEWARE,)),
    EvalCase("What does Dashboard.jsx import?", "dependency", ("client/src/pages/Dashboard.jsx",)),
    EvalCase(
        "What could break if I rename the streak field in models/Habit.js?", "impact", ("server/models/Habit.js",),
    ),
    EvalCase(
        "If I change AuthContext, which pages are affected?", "impact", ("client/src/context/AuthContext.jsx",),
    ),
    EvalCase("Hi! What can you help me with?", "general"),
    EvalCase(
        "And which files import it?", "dependency", ("server/routes/habitRoutes.js",),
        history=asked(
            "What does habitRoutes.js do?",
            "It defines the API routes for habits: creating, listing, marking as done, undoing, editing and deleting.",
        ),
        note="follow-up",
    ),
    EvalCase(
        "What would break if I deleted that file?", "impact", ("server/models/User.js",),
        history=asked("Where is the User model defined?", "The User model is defined in server/models/User.js."),
        note="follow-up",
    ),
    EvalCase(
        "And how is it deleted?", "search",
        history=asked(
            "How is a habit created?",
            "The client sends the habit's name to the server, which saves it for the logged-in user.",
        ),
        note="follow-up",
    ),
    EvalCase("It doesn't work, why?", "general", note="vague"),
    EvalCase("What's a good recipe for banana bread?", "general", note="off-topic"),
]

# Written after the first eval showed that "dependency" was taken for "search",
# and before the prompt was changed for it. Scored separately, so they show
# whether the change also helps with questions it wasn't made from.
NEW_CASES = [
    EvalCase("Which components use Avatar.jsx?", "dependency", ("client/src/components/Avatar.jsx",)),
    EvalCase("Where is SideNav imported?", "dependency", ("client/src/components/SideNav.jsx",)),
    EvalCase("What packages does userRoutes.js rely on?", "dependency", ("server/routes/userRoutes.js",)),
    EvalCase("Which route handles login?", "search"),
    EvalCase("Where does the server connect to the database?", "search"),
    EvalCase("Where in Settings.jsx is the password changed?", "search", ("client/src/pages/Settings.jsx",)),
]
