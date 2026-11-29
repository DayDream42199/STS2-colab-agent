STS2 CO-OP DEMO: SERVER  (the host runs this; up to 3 people + the trained AI partner, over a local network)
==========================================================================================================

This folder runs on its own. You can move it anywhere; it doesn't need the rest of the repository.

WHAT YOU NEED
  Python 3.10 or newer on this computer.
    Windows: https://www.python.org/downloads/  (tick "Add python.exe to PATH" in the installer)
    Mac:     the python.org installer
  The players need only a web browser, on the same Wi-Fi / network.

START
  Windows:  double-click  "Start (Windows).bat"
  Mac:      double-click  "Start (Mac).command"   (first time: right-click > Open, then Open)
  Linux:    ./start.sh

  The first start makes a private Python environment inside this folder (the hidden ".venv" folder: numpy and
  gymnasium only, about a 20 MB download, under 100 MB on disk). Nothing is installed or cached anywhere else, and
  the AI runs on plain numpy (no PyTorch). To remove everything, delete this folder.

  It asks how many people will play, then prints an address and a room code, like
      http://192.168.1.23:8765/?room=KXQP
  Send the address to the players (or they use the client folder and type the address and code). The host plays
  too, in a browser on this computer. The first fight starts when every seat is taken. This window is only the
  server: keep it open while you play; closing it stops the game.

  The AI partner is a client of the server, like the players: agent_client.py, a separate program holding the
  Characteristic Analyzer and the trained AI. The server starts it by itself on this computer, and it joins over the
  network. To run it yourself instead (another window, or another computer with a copy of this folder), start the
  server with --no-agent-client, then double-click "Start AI Partner (Windows).bat" / "Start AI Partner (Mac).command"
  (Linux: ./start_ai_partner.sh) and type the address and room code. If it closes during a game, start it again: the
  server sends it the turns so far, and the game carries on where it was.

  Windows may ask whether Python can use the network: allow it on PRIVATE networks, or the others can't connect.

HOW A TURN WORKS
  - Everyone plays at the same time, in any order. Click a card, then (if it asks) who gets it.
  - PASS lets the others move. When every person still in the turn has passed, the AI partner moves.
    If anyone plays a card after you passed, you get to move again.
  - END TURN is final for that round. Enemies attack once every player has ended their turn.
  - The right-hand panel shows what the AI partner has worked out about each teammate from how they play (its
    Characteristic Analyzer: A aggression, S scaling, T teamwork). That is all it knows about you.
  - Every player is dealt the "Helper" deck preset: 4 Block cards, 5 attacks, 3 skills, 2 powers and 3 co-op
    cards aimed at a teammate (Lift, Intercept, Rally, Coordinate, Believe in You, ...).
  - 3 fights by default, getting harder: an easy fight, an elite, then a boss.

RESULTS
  Every fight is saved to the "results" folder (one .jsonl file per session): the lineup, decks, every card played,
  the result, and each teammate's profile after every round.

WHAT'S IN HERE
  server.py         the server (the web side and the start-up)
  lan_game.py       seats, turns, what each page shows, the session log
  agent_link.py     the server's side of the AI partner's client: what it sends the client and what comes back
  agent_client.py   the AI partner, a client of the server: the Characteristic Analyzer and the trained AI
  numpy_policy.py   the trained AI's network in plain numpy (used by agent_client.py)
  web/index.html    the game page the players' browsers get
  model/            the trained AI (exported from CollabAgentTraining/runs/allcards_4m_s1)
  lib/              a copy of the agent's code, the Characteristic Analyzer and the game engine

OPTIONS (advanced: add them after the Start file on the command line, e.g.  ./start.sh --humans 3 --fights 6)
  --humans 1-3        people playing
  --bots N            scripted teammates in the seats left (people + bots: at most 3)
  --fights N          number of fights (they climb easy, elite, boss and start again)
  --deck-preset NAME  Default, Small, Bloated or Helper (default Helper)
  --full-hp           everyone starts every fight at full HP
  --agent-delay S     seconds the AI pauses before each card (default 0.8)
  --hide-profiles     don't show the AI's profiles on the players' pages
  --port N            if 8765 is taken
  --room CODE         pick the room code yourself
  --no-agent-client   don't start the AI partner's client here; start agent_client.py yourself

TROUBLE?
  Others can't connect: same network?  Allowed Python through the firewall?  Some guest / hotel / campus Wi-Fi
  blocks devices from seeing each other: use a phone hotspot or a home router instead.
  "Port is in use": another server window is still open. Close it, or start with --port 8766.
  Setup stopped halfway: check the internet connection and start again (it starts the setup over).
