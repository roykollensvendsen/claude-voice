# The org chart

When many Claude Code sessions work for one owner, they belong to larger pieces
of work: a programme, such as the voice bridge and its plugins, made of
components, such as one plugin each. A few sessions also hold a role, such as
the manager or the one that looks after quality.

The bridge works this out for every running session from two things it already
knows, the session's folder and its name, and from one optional file per
programme. Nobody tags a session by hand, and no session is renamed.

## What every session gets

| Field | Comes from | Empty when |
| --- | --- | --- |
| programme | the session's folder, matched against the programmes' folders, or its role | the folder is in no programme: the session is shown under "Other" |
| component | the session's folder | the folder is in no component, or the session holds a programme-wide role |
| role | the session's name, listed under a role | the session is an ordinary worker |
| machine | the machine it runs on | it runs on this computer |

A folder inside a component's folder belongs to it, so a git worktree under a
repository is placed with the repository. When folders are nested, the deepest
one wins.

## The address

Each session in a programme also gets an address: the programme, the component
and the role, joined with `/`, leaving out the empty ones. A programme-wide role
has no component, so the manager of `acme` is `acme/manager`, and the quality
role of its arm component is `acme/arm/quality`. A worker on the arm is
`acme/arm`.

Every voice tool that takes a session name also takes its address, or the end
of it, as long as that names one session: `manager`, when only one programme
has one, or `arm/quality`. Each part may be given by its code, its name or one
of its aliases. When the words fit more than one session, the tool answers
with the choices to ask the owner, and never guesses. A session's own name, id
and number keep working as before, and come first.

## The file

One file per programme, `.claude/org.toml` in the programme's main repository.
It is optional; a programme without one is simply not shown. The `org-chart`
skill in [.claude/skills/org-chart](../.claude/skills/org-chart/SKILL.md) finds
sessions that belong together, proposes the file, and writes it on your yes. This one, for a
made-up programme, is also in
[examples/acme-robots/.claude/org.toml](examples/acme-robots/.claude/org.toml):

```toml
[programme]
code = "acme"                    # short: lowercase letters, digits and dashes
name = "Acme Robots"             # how it is said and shown
aliases = ["robots"]             # other words the owner uses for it
order = 1                        # where it is listed; optional

[components.arm]
name = "Robot arm"
aliases = ["the arm"]
folders = ["."]                  # relative to this repository: "." is the repository itself
remotes = []

[components.vision]
name = "Vision"
folders = ["../acme-vision"]     # a repository next to this one
remotes = ["acme/vision"]        # or found by its git remote, owner/name

[roles.manager]                  # no component: the role is programme-wide
name = "Manager"
purpose = "Keeps the overview and brings the owner's decisions to the others."
sessions = ["acme-robots"]       # the session names that fill it
limits = "Never merges someone else's pull request without the owner."
send_here = ["decisions", "proposals"]

[roles.quality]
component = "arm"                # a role inside one component
name = "Quality"
purpose = "Watches the arm's tests and measurements."
sessions = ["arm-quality"]
limits = "Changes tests, never the arm's code."
send_here = ["quality", "facts"]
```

- A folder is always relative to the repository that holds the file, never an
  absolute path or one starting with `~`, so the file works in anyone's clone.
  A folder with a root or a drive, such as `/x`, `\x` or `C:/x`, is refused on
  every system, Windows included. A folder that is not relative is left out,
  with a warning.
- A name is said aloud and written into a manager's lines, so it is a plain
  name: letters, digits, spaces and `. , ' ( ) -`, up to 64 characters. Any
  other name is left out with a warning, and the code stands in for it.
- A remote is matched against the `git remote` addresses of the session's
  folder, when no folder matched.
- `send_here` says what to send to the role: `facts`, `proposals`,
  `decisions` or `quality`.

These org roles are not the bridge's start roles (`roles.toml`, such as
`contribute`), which say how to start a new session for a task.

## Idle builders

A programme can ask the bridge to say when all its builders sit idle while its
work list still has work for them. Four optional keys turn it on:

```toml
[programme]
code = "acme"
backlog = "acme-queue.md"   # the work list, a file in ~/.local/state/claude-voice/
idle_after_min = 15         # how long every builder has been idle first; 15 when left out
idle_report = true          # the voice hears it too; only the manager does when left out

[roles.builder]
name = "Builder"
sessions = ["acme-builder"]
builder = true              # this role builds
```

- **A builder** is a role with `builder = true`. A role with no `builder` key whose
  code contains `builder` counts too, and `org check` warns "builder by name; mark
  it". `builder = false` is never one.
- **Idle** means Claude Code shows the session as `idle`, and has for at least
  `idle_after_min` minutes. A session that is `busy`, runs a command of its own
  (`shell`) or waits on a permission prompt (`waiting`) is not idle: the last is
  waiting on someone, and the approvals already say so. A builder role with no
  running session counts as idle.
- **The work list** is a Markdown file the manager keeps, in the form the night
  queue uses. Each item is a list line at the left margin. A line indented under
  it says what became of it: `lane1: taken 23:55`, `done: ...` or
  `blocked: why`. An item with no taken or done line waits; a blocked one is
  counted apart. Only a file inside the state folder is read: a name that is
  absolute, holds `..` or passes a symlink is refused, never opened, and
  `org check` warns "backlog outside the state folder". A programme with
  builders and no `backlog` is never flagged, and `org check` warns "no backlog
  named".

The bridge looks every minute. When every builder of a programme has been idle
that long and at least one item waits, that is one episode, flagged once:

- the programme's manager, the sessions of the role whose code is `manager`,
  gets one message: "All builders in Acme Robots idle 15 min; 3 items waiting, 2
  blocked." A programme with builders and no such role is warned about in
  `org check`. The message is sent on its own, so a slow courier holds up
  nothing else; one the courier never tried is sent again the next minute, and
  one it may have sent is never sent twice;
- with `idle_report = true`, the voice gets one `whats_new` item of kind
  `idle_builders`: "Acme Robots: all builders idle 15 minutes with 3 items
  waiting, 2 blocked." Between 23.00 and 07.00 the bridge's local time, it is
  held, and comes at 07.00 if the episode still runs then. The manager's message
  goes at once, since managers work at night.

The episode ends when a builder turns busy, or nothing waits any more; the next
one is flagged again. A work list that cannot be read for a moment, such as
one being written, leaves the episode as it stands. Only the programme's name and the two counts are ever
sent, never an item's text. The bridge remembers the episodes it flagged while
it runs, so a restart in the middle of one flags it once more.

### One idle builder

The same look also watches each builder role on its own, while others work.
When all three of these hold, the programme's manager gets one line: "Builder
B6 idle 15 min, holding nothing; 1 free item waiting."

- **Idle.** Every running session of the role has been idle for
  `idle_after_min`. A role with no running session is left to the check above.
- **Holds nothing.** The role holds no live claim from `cv claim`, and no taken
  line names its exact code.
- **A free item waits.** An item is free with no taken, done or blocked line
  under it. If its own line names an issue, as `#12` or `arm#12`, nobody may
  hold a live claim on that issue. A bare `#12` counts as claimed when any
  repository of the programme has a claim on number 12.

When every builder is idle, only the line above is sent, never one per role.
When a claim on the programme's repositories is held by a name that is none of
its role codes, nothing is sent, since who holds what cannot be told. Only the
role's name and the count leave the bridge, never an item's text. The episode
ends when the role moves, takes a claim or a taken line, or no free item is
left. Claims that cannot be read for a moment leave every episode as it stands.

### A silent manager

The same look also watches each programme's manager. When every running
session of the `manager` role has been idle for 30 minutes, and the work list
has items taken and not done, or waiting, the voice gets one `whats_new` item
of kind `silent_manager`: "Acme Robots: the manager has been silent 30 minutes
while 1 item is taken and 2 wait." It comes once per episode, with the same
night rule. A manager that is busy, or waiting on a question, is never silent.
A programme with no manager running is left alone. Nothing is sent to any
session, and nothing is restarted or stopped.

### A role with no movement

A taken line in the work list names the role that took the item, by its code:
`b6: taken 10:15`. The code must equal a role code in that programme's org file
exactly. A session name, a title, another case or another programme's code
names nothing.

An issue a role holds with `cv claim` counts as taken too. The holder is the
role the bridge started, never a name a session typed, and it must also equal a
role code in the org file. Once the claim is released, the item is no longer
taken.

A claim also lapses when every running session of its holder has shown no
movement for two hours. Movement is a transcript that grew or a status that
changed; a session inside a tool call is moving. A holder with no running
session keeps its claim. Another role may then take the issue, and only the old
holder's sessions are told.

Only a builder the bridge started as its role can claim. The bridge's health
check names each running builder role it did not start that way, with the fix:
close that session and start it again by its role.

When none of that role's running sessions has moved for 30 minutes, the
programme's manager gets one line: "Builder B6 has shown no movement for 30 min
on a taken item." Movement means the conversation grew or the status changed.
A session whose last entry is a tool call with no result yet never counts as
still, so a long test run is left alone. A role with no running session is left
to the idle check above.

Only the role's name from the org file is sent, never the item's text. The
episode ends when the role moves, or the item is done or no longer taken. The
bridge never types into the working session, and stops or restarts nothing.

## Which files the bridge reads

Only files in folders it already knows: its own clone, the plugin folders in its
settings, and the project folders it lists (every folder directly under its
project root). It looks again every ten seconds, so an edited file is seen
without a restart.

A project folder the bridge is not allowed to open is reported as a file that
cannot be read. The rest of the chart is still read, and nothing else fails.

## Checking a file

`claude-voice org check` reads the same files the bridge reads. Here it is with
the example as the only project, on a computer where none of its sessions runs:

```console
$ env HOME=/nonexistent CLAUDE_VOICE_ROOT=docs/examples claude-voice org check
acme: component vision: folder ../acme-vision does not exist
acme: role manager names session 'acme-robots', which is not running
acme: role quality names session 'arm-quality', which is not running
```

It warns when a role names a session that is not running, a folder that does
not exist, a component the file does not declare, or something to send that is
not one of the four. These are warnings, about how things stand now. A mistake
in a file itself, such as one that cannot be read, a programme with no code or a
folder that is not relative, is an error, and the command then exits with 1.

`claude-voice org` prints the chart as the voice hears it:

```console
$ env HOME=/nonexistent CLAUDE_VOICE_ROOT=docs/examples claude-voice org
Acme Robots (acme): manager, acme-robots, not running; send decisions, proposals.
Acme Robots (acme): arm quality, arm-quality, not running; send quality, facts.
```

## Hints for the sessions in no programme

Sessions under "Other" sometimes look like one piece of work that has no file
yet. The bridge then suggests it, as `programme_hints` next to the sessions:

```json
[{"id": "h-3f2a9c01b7", "sessions": ["5f3c…", "9a1d…"], "reason": "prefix",
  "detail": "acme-", "messages": null}]
```

- Only sessions in no programme are hinted, and a hint holds two or more.
- Each session is in one hint at most, by the strongest reason it has:
  - `messages`: they sent each other messages in the last seven days. `messages`
    is how many, each counted once, and `detail` is `null`.
  - `folder`: they work in the same project folder, a worktree counting as its
    repository. `detail` is the folder's name. The project root itself is not one.
  - `prefix`: their names start the same way, up to and including a dash, such
    as `acme-`. The prefix is four characters or more, and the longest shared
    one wins. `detail` is the prefix.
- `sessions` lists the ids in sorted order. `id` is `h-` and a short hash of
  them, so it stays the same while the same sessions belong together.

The messages are counted from the transcripts the session tree already reads,
from where each stopped, at most every ten seconds. The hints only suggest: the
chart still changes in its file and nowhere else.

## Running a programme day to day

The habits that keep a programme moving are in the org-chart skill's
[patterns](../.claude/skills/org-chart/references/patterns.md#running-a-programme-day-to-day).
Two of them are for every session:

- **Take an item the moment you start on it.** Assign its issue at once:
  `gh issue edit N --repo R --add-assignee @me`. If there is no issue, open a
  draft PR with your first commit. Unassign if you drop it. The board sync
  (`claude-voice tracker sync`) puts an assigned issue and a draft PR under
  In progress, and a dropped issue back under To do.
- **Keep the board true by doing the step, not by moving cards.** The sync owns
  every column but Backlog, To do and Blocked. A reviewer claims a review with
  `claude-voice tracker claim`. A stuck role moves its item to Blocked and fills
  in "Blocked by". Nobody merges because of a column.

## Who reads it

- The voice: the `org_chart` tool gives the whole chart in a few short lines,
  one per role, and one more for the sessions in no programme.
- The phone page: each session in `GET /api/v1/sessions` carries its fields,
  and `GET /api/v1/org/{programme}` gives a programme's roles, who fills them
  and which have no running session; see
  [the event API](event-api.md#the-org-chart). The same list carries
  `programme_hints`, and the `programme_hints` event says when they change.

Both only read. The chart changes in the file and nowhere else.
