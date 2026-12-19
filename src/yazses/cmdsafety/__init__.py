"""Terminal Command Safety Gate (ADR-v2-065).

Hold a destructive shell command until spoken confirmation when dictation targets a terminal. The
``classify`` module is the pure risk ruleset + confirm state machine; focus-is-a-terminal
detection and a fuzzy classifier are deferred. OFF by default.

The spoken confirm is an exact word within a short window, not authentication: any voice the
microphone hears can say it while a command is held. A speaker check is ``[voiceguard]`` (opt-in),
which runs on the burst before this gate and fails open when it cannot judge (#1019).
"""
