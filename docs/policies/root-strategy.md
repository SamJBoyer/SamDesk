# Root strategy

This project uses the following structure at the root of the project. Use this as a guide to place new files: 

root/
- docs/: all documentation goes in here. 
- output/: contains the output from source
- source/: contains all source code.
- tools/: tools for users and agents to use while developing. If tools was deleted, nothing about the behaviour of source should change.
- tests/: all tests go in here. 

Standards: 
- files that beging with a dot (.) can stay in root. This includes .gitignore, .vscode, .cursor, and other folders and files typically stored in a project's root that shouldn't go into our subfolders. README.md and AGENTS.md can go in the root.
- code necessary for the project's functionality MUST belong in source. If everything else but source was deleted, the project should still be runnable. 
- tools must not contain code that the user needs to run the project. Tools exclusivly contains internal development tools useful for working on the project .
- if tests were deleted, the project should still run with no differences in behaviour 
- output includes all data harvested/produced from the project during runtime, including logs, performance stats, data, etc. 
- Don't be dogmatic. Using this organizational strategy doesn't forbid the existance of other folders in root, and different projects will have different needs for root level folders 
- If the project has any reason to not use this, or if it fights the conventional setup, you have permission to ignore it.
