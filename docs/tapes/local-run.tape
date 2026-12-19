Output docs/assets/local-run.gif
Set Height 520
Set WaitPattern /docchat \$\s*$/
Source docs/tapes/common.tape

Type "# One command: app + Postgres/pgvector + Prometheus + Grafana + Uptime Kuma"
Enter
Type "COMPOSE_PROGRESS=quiet make up"
Enter
Wait+Screen@240s /Uptime Kuma/
Wait@30s
Sleep 1s

Type "curl -s -F 'file=@samples/platform-handbook.pdf;type=application/pdf' localhost:8000/api/documents | jq -c"
Enter
Wait@30s
Sleep 2s

Type `curl -s localhost:8000/api/chat -H 'content-type: application/json' \`
Enter
Type `  -d '{"question":"How long are backups kept?"}' | jq '{answer, sources: [.citations[] | select(.cited) | {filename, page, score}]}'`
Enter
Wait@60s
Sleep 4s

Type "curl -s localhost:8000/readyz | jq -c"
Enter
Sleep 4s
