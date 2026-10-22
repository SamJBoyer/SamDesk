we're doing a re-arrangment. the only things at the room folder should be files that start with a dot (.gitignore, .vscode, etc.) and the folders source, tests, tools, graphs, metrics, and docs. we're implementhing this method of organization: 


docs: stores documentation about what the project is, what the project does, and the status of the project. all documentation belongs in here 

source: the code for the project. if the everything else besides the source folder was deleted, the project should still be mostly runnable with some quick installation work. source is the heart of the project 

tests: contains all the testing code for source. if tests were deleted, ti shouldn't effect the project's ability to run. 

tools: scripts and stuff that helps agents/users work inside the project. if tools were deleted it shouldn't affect the project's runnability 

metrics: observibility metrics like logs, performance tracking ,etc. 