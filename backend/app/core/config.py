from dotenv import load_dotenv
import os

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")

JWT_SECRET_KEY = os.getenv("JWT_SECRET_KEY")
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM")
ACCESS_TOKEN_EXPIRE_MINUTES = int(
    os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", 30)
)

# Where uploaded/cloned repo files get stored on disk.
# Defaults to a local folder if not set in .env - fine for dev,
# you'll likely point this at a real volume/bucket in production.
REPO_STORAGE_DIR = os.getenv("REPO_STORAGE_DIR", "storage/repos")

# API key for Groq - the LLM provider behind the chat.
GROQ_API_KEY = os.getenv("GROQ_API_KEY")

# Chat models. Groq's limits are per model, so a small one understands the
# question and a bigger one answers it. The fallback runs on Cloudflare and
# takes over when Groq fails.
CHAT_CLASSIFIER_MODEL = os.getenv("CHAT_CLASSIFIER_MODEL", "openai/gpt-oss-20b")
CHAT_ANSWER_MODEL = os.getenv("CHAT_ANSWER_MODEL", "openai/gpt-oss-120b")
CHAT_FALLBACK_MODEL = os.getenv("CHAT_FALLBACK_MODEL", "@cf/google/gemma-4-26b-a4b-it")

# Cloudflare Workers AI - turns text into vectors and writes the summaries.
CLOUDFLARE_ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID")
CLOUDFLARE_API_TOKEN = os.getenv("CLOUDFLARE_API_TOKEN")

# Which model writes the file and repo summaries.
SUMMARY_MODEL = os.getenv("SUMMARY_MODEL", "@cf/google/gemma-4-26b-a4b-it")

# Which embedding model to use, and how many numbers each of its vectors has.
# Changing either means every repo must be embedded again.
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "@cf/qwen/qwen3-embedding-0.6b")
EMBEDDING_DIMENSIONS = int(os.getenv("EMBEDDING_DIMENSIONS", 1024))

# Qdrant - the database the vectors are stored in and searched with.
# Each Postgres database needs its OWN collection: at startup, the app deletes
# the points of every repo it can't find in Postgres. If two databases shared
# a collection, each would delete the other one's vectors.
QDRANT_URL = os.getenv("QDRANT_URL", "http://localhost:6333")
QDRANT_COLLECTION = os.getenv("QDRANT_COLLECTION", "code_chunks")
