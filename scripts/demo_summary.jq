# One line per found field: name, evidence page, value (evidence ids dropped for width).
.fields | to_entries[] | select(.value.status == "found")
| "\(.key)\t p.\(.value.evidence[0].page)\t \(.value.value | walk(if type == "object" then del(.evidence_ids) else . end) | tojson)"
