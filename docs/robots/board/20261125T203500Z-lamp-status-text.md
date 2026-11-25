# Lamp status text

## Issue

A status sentence was drawn in the lamp row. Issue Selector showed `WORK_ORDER mode · factory picks the branch` beside the connection lamp. Branch Selector, Merge Resolver, Freehand Command, and Cursor Skill did the same with their own status words. The lamp is the status. The sentence was in its place.

## Change

Those lines are not drawn. The value stays on `status_text` (Freehand Command: `mark`) so a test and `read_face` still read it.

Issue Selector's mode line is the multiplexer tooltip (`WORK_ORDER mode · factory picks the branch · click switches`, and the same shape for the other positions). A poll or a dispatch is appended to the connection-lamp legend. That legend stays `green: connected · blue: connecting · red: error`, and the lamp stays red until a poll connects. Merge Resolver's base name stays on the TARGET row and at the front of the lamp hover. Branch Selector's connection hover stays the shared legend.

## Notes

`docs/robots/ROBOTS.md` still describes those sentences as a status line on the face. Do not edit it except on a synthesis task.
