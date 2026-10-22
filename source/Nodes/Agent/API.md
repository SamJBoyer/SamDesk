<API>

WAKE
Start a fake run on this node. A sleeping agent goes to work for a couple of
seconds, spending tokens while it runs; an agent asking for attention is
acknowledged and goes back to sleep; an agent already working ignores the call.
Incoming WILDCARD calls this method, and so does a click on the face. When the
run finishes the node emits on its WILDCARD source.

STATUS
Stateless read of one hosted node: state (sleeping, working, attention), tokens
spent this session, display name, role chip, avatar shape, and avatar color.
Empty when nothing is hosted under that tag.

</API>
<connections>

SINK for WILDCARD -> WAKE
SOURCE FOR WILDCARD (emits when a run finishes)

</connections>
