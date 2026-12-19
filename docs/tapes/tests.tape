Output docs/assets/tests.gif
Set Height 300
Source docs/tapes/common.tape

Type "make lint"
Enter
Wait+Screen@60s /already formatted/
Sleep 1s

Type "# LLM mocked, real Postgres+pgvector, real fastembed model"
Enter
Type "RUN_SLOW=1 EMBEDDING_CACHE_DIR=.cache/models uv run pytest"
Enter
Wait+Screen@180s /passed/
Sleep 4s
