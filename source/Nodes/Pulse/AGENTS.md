This folder contains code for programming a node.

The purpose of a node:

Nodes should be simple and useful. Nodes have 2 reasons for existing:
 - Providing visual information through texts, graphs, diagrams, flowcharts, colors, etc. Visual information helps the user by presenting useful information while reducing cognitive overhead. Visual information should be pretty and aesthetically pleasing. Feel free to use pulsing lights and other neat tricks to improve the aesthetic.
 - Flow control by providing the user with an interface they use to control the flow of the graph or add information in real-time. The user will always explicitly design the node’s flow control use-cases.


Nodes without clear visual information or flow-control shouldn’t exist.
API design:


Think of a node as an object with public and private functions. A node’s public functions represent functionalities of the node reachable by the user, an agent, or the Canvas for testing. Private methods that are required to implement the API should be name-mangeled with underscores, but can be created at will.


Public functions go in an API.md document which explains how to use the public functions and what they do.  Don’t add new functions to the API without consulting a person.
GUI Design:


Allows refer to the layout.png document for the layout of the node. Follow this layout, but feel free to improve the spacing/style as needed to create the best result. Remember every api method needs to have a matching UI, so if the layout doesn’t have enough elements to match each UI, or you’re confused about which method matches which UI element, always stop and ask the user.


When implementing connections, always refer to the Canvas guide on possible connections and style guides.


All interactable GUI elements must have a tag so they can be referenced. Public methods are designed stateless with ID tags and first-class methods being used
to specify behaviour. 

For example,
we might have 2 API methods LIST_TICKETS and SEND_TICKET. To send a specific ticket, use the id from LIST_TICKETS.

Rules:
Nodes share space on a canvas with other nodes. Therefore, their GUIS should be conservative of their space to avoid over-crowding the canvas. Nodes must have appropriate padding around edges and elements without having extended space with no UI elements.  
Text should NEVER include long GUID, ID tags, full logs, or be cut off. Text should never explain what a UI does. Instead hovering over an UI will create a tool-tip with an explanation.
GUIS should conform to the current style as much as possible.
GUIS should always have a colored border around them with a padded header with the node’s name.
Nodes are always rectangular with softly rounded corners.
When the canvas scales all nodes maintain their position but scale proportionally. Its up to the node to decide how to scale its GUI elements proportionally.










