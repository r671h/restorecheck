# vhs script for the README demo GIF: https://github.com/charmbracelet/vhs
# Start the demo first (cd examples/compose && docker compose up -d --build), then: vhs docs/demo.tape
Output docs/demo.gif
Set FontSize 16
Set Width 1200
Set Height 700
Set TypingSpeed 40ms

Type "cd examples/compose" Enter
Sleep 500ms
Type "docker compose run --rm --no-deps restorecheck run --target shop" Enter
Sleep 15s
Type "./break-backup.sh" Enter
Sleep 6s
Type "docker compose run --rm --no-deps restorecheck run --target shop; echo exit code: $?" Enter
Sleep 15s
