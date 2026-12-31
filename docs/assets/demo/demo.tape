# One instance file, one running Runner, and a plan with no change. Run it through
# record.py, which supplies the output and the session that the hidden line enters.

Set Shell bash
# The widest line, the output of status, has 120 columns. These two sizes give 125.
Set FontSize 16
Set LetterSpacing 0
Set Width 1200
Set Height 600
Set Padding 24
# TokyoNight with brighter plain text. Its own foreground is dimmer than its green.
Set Theme { "name": "TokyoNight, brighter text", "background": "#16161e", "foreground": "#c0caf5", "black": "#363b54", "red": "#f7768e", "green": "#41a6b5", "yellow": "#e0af68", "blue": "#7aa2f7", "magenta": "#bb9af7", "cyan": "#7dcfff", "white": "#a9b1d6", "brightBlack": "#565f89", "brightRed": "#f7768e", "brightGreen": "#41a6b5", "brightYellow": "#e0af68", "brightBlue": "#7aa2f7", "brightMagenta": "#bb9af7", "brightCyan": "#7dcfff", "brightWhite": "#c0caf5" }
Set TypingSpeed 40ms
Set WaitPattern /^\$\s*$/
Set WaitTimeout 5m

Hide
Type 'source "$RUNNERCTL_DEMO_ENTER"'
Enter
Wait
Type "clear"
Enter
Wait
Show

Type "cat frontend.toml"
Enter
Wait
Sleep 3s

Type "sudo runnerctl -c frontend.toml status frontend"
Enter
Wait
Sleep 2s

Type "sudo runnerctl -c frontend.toml reconcile frontend"
Enter
Sleep 500ms
Wait
Sleep 1500ms

Type "sudo runnerctl -c frontend.toml status frontend"
Enter
Wait
Sleep 2500ms

Type "sudo runnerctl -c frontend.toml plan frontend"
Enter
Wait
Sleep 4s
