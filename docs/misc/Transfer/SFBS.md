I'm hunting down bad abstractions, features, and other bloat in this repo. I did not write any of this code. It was all written by agents. What I need you to do is look for the code-based explanations behind undesirable behaviors and assess whether or not they are fundamentally bad ideas or simply poorly executed. I then want us to root out the poor ideas and remove them.

Always start from first principles and use evidence in tests/logs as a last step. Just Because something doesn't generate errors in the logs doesn't mean that it is a good feature. Bad features can also fail without generating errors in the logs.

Ask questions to capture users intent.