# One instance file, one running Runner, and a plan with no change. Run it through
# record.py, which supplies the output and the session that the hidden line enters.

Set Shell bash
Set FontSize 20
Set Width 1200
Set Height 600
Set Padding 24
Set Theme "TokyoNight"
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
