# connected_folder

- module: samdesk_contracts.cables
- signature: connected_folder(sink_node_tag) -> FolderGrant | None
- when: A FOLDER sink wants the grant named on folder.in. None when the pin is unconnected or empty. Raises FolderNotGranted when this computer does not grant that name. The cable carries the name, never a path.
- replaces: nothing
