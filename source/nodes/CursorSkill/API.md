<API>

LIST_SKILLS(tag_prefix) → [name, ...]
Skill directories under `.cursor/skills` at the current REPO and TARGET.
A name is the directory path relative to `.cursor/skills`. Empty when nothing
is listed yet, the repo has no skills, or the tag is not hosted.

SELECT_SKILL(tag_prefix, skill) → bool
Select one name from LIST_SKILLS and hold its SKILL.md on COMMAND as
`{"instructions", "title"}`. The text starts with one line naming the skill
and its path. False when the
name is absent or the tag is not hosted.

</API>
<connections>

REPO input
TARGET input
COMMAND output

</connections>
