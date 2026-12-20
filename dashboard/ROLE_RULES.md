## 메일 본문 형식

- Markdown으로 쓴다. 표·다이어그램·차트는 필요할 때만 쓰고, 결론은 항상 글로도 쓴다.
- **본문에 `---`만 있는 줄을 쓰지 않는다** (코드 블록 안도 마찬가지). 메일 구분선이라 그 아래가 잘린다.
- 본문에 백틱, `$`, `\`가 있으면 셸이 바꾸지 못하게 heredoc으로 보낸다 (`agt send`도 같다).
  ```bash
  agt reply <내 이름> <MSG-id> "$(cat <<'EOF'
  본문
  EOF
  )"
  ```
- 코드 블록에는 언어를 적는다 (`python`, `diff` 등). 수식은 `$...$`, 흐름이나 구조는 `mermaid` 블록으로 쓴다.
- 수치 비교는 `chart` 블록에 JSON으로 쓴다: `{"type":"bar","labels":["전","후"],"series":[{"name":"시간 (ms)","data":[120,null]}]}`
  `type`은 bar, line, pie. `data` 개수는 `labels`와 같아야 하고, 없는 값은 지어내지 말고 `null`로 둔다.
