## worklists/invalid/ directory

Invalid worklists live here and exist to test our worklist-parsing and robot-piloting code.

Invalid examples so far:

NO_ROBOTS.txt — there are no robots defined in this one, so no solution can be built. Should cause an error upon parsing.
ROBOT_OUT_OF_BOUNDS.txt — the robot is defined as living off of the grid that it works within. Should cause an error upon parsing.
TOO_MANY_SKUS.txt — an order consists of a SKU list where at least one SKU isn't defined. Should cause an error upon parsing.
ROBOTS_OVERLAPPING.txt — robots are defined as existing in the same square as one another. This violates the Collision rule defined in the main README.md and should cause an error upon parsing.

We'll add more invalid examples as we go to harden our order parser. Always consult with the user before adding a file here — they need to review any files here before they're checked in or you work with them.
