<API>

LIST_NOTES
Stickies on this board: id, text, color (teal, magenta, amber, board), and frame id. Empty when that tag is not hosted.

ADD_NOTE
Add a sticky. Optional text, and a frame id from LIST_FRAMES. Returns the new id. The note button calls this for the pulsing row's frame.

SET_NOTE
Replace one sticky's text. The sticky's field calls this.

REMOVE_NOTE
Remove one sticky. The cut button calls this when a sticky is pulsing.

CYCLE_NOTE
Advance one sticky through teal, magenta, amber, and board. Returns the new color, or empty when that sticky is not on the board. The hue button calls this for the pulsing sticky.

LIST_FRAMES
Frames on this board: id and name. Empty when that tag is not hosted.

ADD_FRAME
Add a named frame. Returns the new id. The frame button calls this.

SET_FRAME
Rename one frame. The frame's field calls this.

REMOVE_FRAME
Remove one frame. Its stickies stay, ungrouped. The cut button calls this when a frame is pulsing.

</API>
<connections>

no pins

</connections>
