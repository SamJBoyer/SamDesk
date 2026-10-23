# Catalog class colors

Task note, not a function card.

**Issue.** Each catalog icon and title bar kept its own hue, so Cloud Factory (indigo) and Cloud Remote (teal) did not read as one class, and Pulse shared teal with WorkDispatcher. Git was pine. The issue builder had no mark, so the palette drew a GI monogram. WorkDispatcher's button was `Etc/Artwork/ticket.png`, which replaced the generated ticket and could not take the class color. Removed nodes (agent, squad, oscillator, chroma, stage, pr manager) are not drawn again.

**Change.** `samdesk_contracts.chrome` costumes share one dark title and one bright hover per class. Cloud Factory and Cloud Remote are purple. WorkDispatcher and MergeManager are orange. Git and the issue builder are blue. Pulse is red. Folder stays olive. The catalog ring uses that hover color. Git, the issue builder, and Pulse fill the tile with it and stamp the drawing in paper. The issue builder is a bullet and three lines. WorkDispatcher passes `icon=None`, so the generated ticket is the palette button. The shipped ticket file is unused.

**Behavior to know.** Title bars stay the dark half so paper titles stay readable. The bright half is the icon ring or the icon fill. `engine.icons._MARKS` lists only the live catalog names.
