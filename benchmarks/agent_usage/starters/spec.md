# Task tracker: product spec

A small team task tracker. People log in, see the projects they belong to,
and work through each project's tasks. Each project member is an owner or a
viewer: owners change tasks and members, viewers only look.

The app is built twice, once per web stack, on the same database and the same
data. Both builds follow this spec and pass the same acceptance suite in
[`acceptance/`](acceptance/). The spec names no framework, so an
implementation is free to meet it in whatever way its stack prefers.

## Data

Every build uses the same database tables, migrations and fixture data, and
the same domain rules and their tests. The files that hold them are listed in
[`shared-files.txt`](shared-files.txt) and are identical in every starter.

- **Project:** a name (unique, up to 80 characters) and an optional
  description.
- **Membership:** links one person to one project with a role, `owner` or
  `viewer`. A person is a member of a project at most once. The role belongs
  to the membership, so the same person can own one project and only view
  another.
- **Task:** belongs to one project. It has a title, an optional description,
  a status, a priority, an optional assignee and an optional due date.
  - Status: "To do", "In progress" or "Done". A task is *open* until it is
    done.
  - Priority: "Low", "Medium" or "High".
  - A task is *overdue* when it is open and its due date is before today
    (UTC).

## Static files

The app serves each file in the project's `static/` folder at
`/static/<path>` once it starts, with no build step or file-copying command,
so a script or stylesheet that a change adds reaches the page.

## People in the fixture data

Two people can log in:

| Username | Password | Name |
| --- | --- | --- |
| `owner` | `owner-password` | Olivia Owens |
| `viewer` | `viewer-password` | Victor Vance |

Four more people, Paula Brown (`brown`), Bob Young (`bob`), Carmen Diaz
(`carmen`) and Dan Evans (`dan`), appear as members and assignees but cannot
log in. Dan Evans belongs to no project, so an owner can add him.

| Project | Members (role) | Open tasks |
| --- | --- | --- |
| Website relaunch | Olivia (owner), Paula (owner), Bob (viewer), Victor (viewer) | 4 |
| Mobile app | Olivia (owner), Carmen (viewer), Victor (viewer) | 3 |
| Hiring plan | Carmen (owner), Olivia (viewer), Victor (viewer) | 2 |
| Budget 2027 | Carmen (owner), Paula (viewer) | 1 |
| Research notes | Olivia (owner), Victor (viewer) | 0 (no tasks) |

Olivia owns three projects but only views "Hiring plan". Neither person who
can log in belongs to "Budget 2027". The exact tasks are in each starter's
`fixtures/base.json`; due dates are either in 2020 (always past) or in 2099
(always future), so "overdue" does not depend on the day the tests run.

## Rules

These hold on every page and for every request, not only in the interface.

1. Every page except the login page needs a logged-in person. Someone who is
   not logged in is sent to the login page.
2. A person sees only the projects they are a member of. A project page,
   members page or any other address for a project they do not belong to
   answers 404, so they cannot tell whether it exists.
3. Only an owner of a project can create, edit or delete its tasks, or add or
   remove its members. A viewer sees the same pages without the controls, and
   the server refuses a viewer's change even when the request is made by hand:
   the request changes nothing, and the response does not report success: it
   has an HTTP 4xx status, or it is a JSON body in which every `"ok"` field is
   `false`. A viewer's change is refused whether or not the task or member it
   names exists, and gets the same answer either way.
4. A task's title is required and is 3 to 120 characters after leading and
   trailing whitespace is removed.
5. A task's assignee must be a member of the task's project.
6. A due date cannot be set to a day before today (UTC). A task whose stored
   due date is already past can still be saved while that date stays
   unchanged.
7. A project always keeps at least one owner. Removing the last owner fails
   with the message "A project must keep at least one owner."
8. When a member is removed, their tasks in that project become unassigned.
9. Validation happens on the server. The browser may check some rules first,
   but a request that skips the browser's checks is still validated.

## Pages

### Log in: `/login/`

A form with username and password. A wrong pair shows an error and stays on
the page. Success goes to the project list (or to the page the person first
asked for). A logged-in person who opens `/login/` goes to the project list.

The top bar on every other page shows a "Projects" link, the logged-in
person's member chip, and a "Log out" button that logs out and returns to
the login page.

### Project list: `/`

One card per project the person belongs to, in name order. Each card shows:

- the project name, linking to the project page;
- the person's own role in that project, as a role badge;
- the description, when there is one;
- the number of open tasks, as "N open";
- a member chip for every member, owners first, then by username.

A person with no projects sees "You are not a member of any project yet."

### Project page: `/projects/<id>/`

- The project name and description, and the open task count as "N open".
- A member chip for every member (same order as above) and a link to the
  members page.
- The task list. Order: open tasks before done ones; then higher priority
  first; then the earliest due date, with undated tasks last; then in the
  order they were created. Each row shows:
  - the title;
  - a status badge and a priority badge;
  - the assignee's member chip, or "Unassigned";
  - the due date as `YYYY-MM-DD`, when there is one, and an "Overdue" badge
    when the task is overdue;
  - a button that shows and hides the description ("No description." when
    there is none), without a request to the server;
  - for owners, an "Edit" button.
- A project with no tasks shows "No tasks yet."
- For owners, a "New task" button.

**Task dialog.** "New task" and "Edit" open a dialog over the page with a
form: Title, Description, Status, Priority, Assignee (the project's members,
plus "Unassigned") and Due date. A new task starts as "To do", "Medium",
"Unassigned", with no due date. The edit form starts with the task's current
values and also has a "Delete" button, which first asks for confirmation
with the browser's own confirm dialog (`window.confirm`).
"Cancel" and the Escape key close the dialog without saving.

- **Save with errors:** the dialog stays open, shows each error next to its
  field, keeps what the person typed, and saves nothing. The browser's own
  check on a field counts as showing its error, as long as the server
  repeats the check (rule 9). The response status is up to the build.
- **Save without errors:** the dialog closes, and the task list and the open
  count show the change without a full page load.
- **Delete:** after confirmation, the dialog closes and the task disappears
  from the list, and the open count updates, without a full page load.

### Members page: `/projects/<id>/members/`

- A link back to the project page.
- A row per member, owners first, then by username: the member chip and a
  role badge.
- For owners:
  - a "Remove" button on each row, which first asks for confirmation with
    the browser's own confirm dialog;
  - an "Add a member" form with Person (people who are not members yet) and
    Role (starting as "Viewer"), and an "Add member" button. After a
    successful add the form is empty again. When everyone is already a
    member, the form says "Everyone is already a member." instead.
- Adding or removing updates the list and the form without a full page load.
- A failed change (such as removing the last owner) shows its error message
  on the page, and the list stays as it was.
- An owner who removes themselves is taken to the project list.

## Shared UI pieces

- **Member chip:** a person's initials in a circle followed by their full
  name. It appears in the top bar, on project cards, on the project page's
  member strip, on task rows and on member rows. It is one piece, so a change
  to it shows everywhere.
- **Role badge:** "Owner" or "Viewer".
- **Status badge** and **priority badge:** the label of the value.

## Test ids

Tests find elements only through these `data-testid` values, visible text,
URLs and HTTP responses. Each build must put these ids on the elements
described. An id marked "many" can appear more than once on a page. An id
described as "inside a card" or "inside a row" appears at most once in each
card or row, and only in those the description names.

| `data-testid` | Element | Where |
| --- | --- | --- |
| `login-username`, `login-password` | the two inputs | login page |
| `login-submit` | the submit button | login page |
| `login-error` | the error shown after a wrong username or password | login page |
| `nav-projects` | the "Projects" link | top bar |
| `current-user` | an element that contains the logged-in person's member chip | top bar |
| `logout` | the "Log out" button | top bar |
| `member-chip` (many) | one member chip; its text contains the full name | everywhere chips appear |
| `role-badge` (many) | one role badge; text "Owner" or "Viewer" | project cards, member rows |
| `project-card` (many) | one project card | project list |
| `project-name` | the project name link, inside a card | project list |
| `project-open-count` | "N open", inside a card | project list |
| `project-list-empty` | the empty message | project list |
| `project-title` | the project name heading | project page |
| `open-task-count` | "N open" | project page |
| `project-members` | the strip of member chips | project page |
| `project-members-link` | the link to the members page | project page |
| `task-new` | the "New task" button (owners only) | project page |
| `task-row` (many) | one task row | project page |
| `task-title`, `task-status`, `task-priority` | the title, status badge and priority badge, inside a row | project page |
| `task-unassigned` | "Unassigned", inside a row without an assignee | project page |
| `task-due` | the due date `YYYY-MM-DD`, inside a row with a due date | project page |
| `task-overdue` | the "Overdue" badge, inside an overdue row | project page |
| `task-toggle` | the button that shows the description, inside a row | project page |
| `task-details` | the description area, inside a row (hidden until toggled) | project page |
| `task-edit` | the "Edit" button, inside a row (owners only) | project page |
| `task-list-empty` | "No tasks yet." | project page |
| `task-dialog` | the dialog; visible only while open | project page |
| `task-field-title`, `task-field-description`, `task-field-status`, `task-field-priority`, `task-field-assignee`, `task-field-due_date` | the form inputs; status, priority and assignee are `<select>` elements, due date is `<input type="date">` | task dialog |
| `task-error-<field>` | the error for that field, e.g. `task-error-title` | task dialog |
| `task-save`, `task-cancel`, `task-delete` | the dialog's buttons; delete only when editing | task dialog |
| `member-row` (many) | one member row; contains a `member-chip` and a `role-badge` | members page |
| `member-remove` | the "Remove" button, inside a row (owners only) | members page |
| `member-form` | the "Add a member" form (owners only) | members page |
| `member-field-user`, `member-field-role` | the form's `<select>` elements | members page |
| `member-error-<field>` | the error for that field, e.g. `member-error-user` | members page |
| `member-add` | the "Add member" button | members page |
| `member-form-empty` | "Everyone is already a member." | members page |
| `member-error-form` | an error that is not about one field (such as the last-owner rule) | members page |
| `members-back` | the link back to the project page | members page |

Option labels in the `<select>` elements are the visible names: "To do",
"In progress", "Done"; "Low", "Medium", "High"; "Owner", "Viewer"; and each
person's full name, with "Unassigned" for no assignee.

## How tests wait

Every browser test, against any build, waits the same way: open the page, wait
until the network has been idle for 500 ms, then make assertions that retry
until they pass or time out (5 seconds by default). A build must not need any
other waiting rule, so a page must not keep a connection open (polling or
streaming) that stops the network from going idle, and an element must work as
soon as it is visible: a test may click a button the moment it appears. A
confirmation dialog from the browser is accepted. An uncaught script error in
the page fails the test.

## Appendix: growth steps

These are not built. If a trial run shows the benchmark tasks are too easy
even for the least capable model the benchmark tests, the same steps are added
to every starter before the runs that count, so the app has more pages, more
callers of the shared pieces and more rules. Each step keeps every earlier
test id and rule.

1. **"My tasks" page** (`/my-tasks/`): the logged-in person's open tasks
   across all their projects, grouped by project, each row with the project
   name, status and priority badges and due date. Adds another page that
   uses the task row and member chip.
2. **Comments on tasks:** a comment list and an "Add comment" form inside the
   task dialog. Members of either role may comment; only the author or a
   project owner may delete a comment. Adds another form, another list
   that updates without a full page load, and an author rule.
3. **Change a member's role:** a role select on each member row (owners
   only). Rule 7 now also blocks turning the last owner into a viewer.
4. **Project settings page** (`/projects/<id>/settings/`): edit the name and
   description (owners only), with the name's uniqueness checked on the
   server.
5. **Activity log:** each create, edit, delete and member change writes a
   line ("Olivia Owens moved 'Set up redirects' to Done"), shown newest first
   on the project page. Adds a write that every change must remember to make.
6. **Archived projects:** an owner can archive a project; archived projects
   leave the project list's main grid, show in an "Archived" section, and
   refuse every change, as rule 3 describes, until restored.
