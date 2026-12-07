# Converge one Runner instance on a fresh host, then preview its removal. Run it through
# record.py, which supplies the output and the session that the hidden line enters.

Set Shell bash
Set FontSize 20
Set Width 1200
Set Height 600
Set Padding 24
Set Theme "TokyoNight"
Set TypingSpeed 60ms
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

Type "runnerctl --version"
Enter
Wait
Sleep 800ms

Type "alias rc='sudo runnerctl -c frontend.toml -c dotnet.toml'"
Enter
Wait
Sleep 500ms

Type "rc validate"
Enter
Wait
Sleep 1s

Type "rc plan frontend"
Enter
Wait
Sleep 3s

Type "rc reconcile frontend"
Enter
Sleep 500ms
Wait
Sleep 1500ms

Type "rc status frontend"
Enter
Wait
Sleep 2s

Type "rc plan frontend"
Enter
Wait
Sleep 2500ms

Type "rc remove frontend"
Enter
Wait
Sleep 4s
