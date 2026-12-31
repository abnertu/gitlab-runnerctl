# Diagnostics

## Verbose output

Use `--verbose` before the command to show public native diagnostics on stderr:

```bash
sudo runnerctl -c frontend.toml --verbose reconcile frontend
```

Without `--verbose`, a successful change hides only its routine lines, such as the progress of an image pull.
Each other line stays visible, so that you see a warning. A successful query prints nothing.
A failure of a public command retains both streams, including partial timeout output.
Diagnostics omit command arguments.
They redact authentication tokens, proxy values and URI credentials.
The output of registration, Runner verification and unrestricted runtime inspection stays suppressed in both modes.
Health probes discard HTTP response bodies and ignore the curl startup configuration.

## Errors

A failed operation prints one line that starts with `runnerctl:` on stderr.
A timeout prints `runnerctl: operation timed out; rerun the selected operation`.
[Commands](reference/commands.md) lists each exit status. The status of a removal preview is not an error.

## Tokens

- `remove` passes the stored token to curl only on stdin.
- No token goes into arguments, logs, progress output or error messages.
