"""The project page: its header, the task board and the task dialog.

- ProjectPage is the page the view renders.
- TaskBoard holds the open count, the task list and the dialog. Its events
  open the dialog (new_task, edit_task) and render the list again (refresh).
- TaskRow is one task. Its "Edit" button tells the board which task to open.
- TaskEditor is the form inside the dialog. Its events save and delete the
  task, then dispatch "TaskEditor:changed", and the board refreshes itself.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass
from typing import Any

from citry import CitryElement, Component
from citry import Events as EventsBase
from citry.ext.events import EventError, actions, event
from django.contrib.auth.models import User
from django.urls import reverse

from tracker import rules
from tracker.access import ProjectAccess, owners_only, project_access
from tracker.citry_app import citry_app
from tracker.forms import TaskForm, field_errors
from tracker.models import Project, Task


class ProjectPage(Component):
    citry = citry_app

    class Kwargs:
        user: User
        csrf_token: str
        project: Project
        can_edit: bool

    class Slots:
        pass

    def template_data(self, kwargs: Kwargs, slots: Slots) -> dict[str, Any]:
        project = kwargs.project
        return {
            "user": kwargs.user,
            "csrf_token": kwargs.csrf_token,
            "project": project,
            "can_edit": kwargs.can_edit,
            "members": list(rules.members_of(project)),
            "projects_url": reverse("tracker:project_list"),
            "members_url": reverse("tracker:project_members", args=[project.pk]),
        }

    template = """
      <c-PageLayout
        c-title="project.name"
        c-user="user"
        c-csrf_token="csrf_token"
      >
        <header class="page-head">
          <div>
            <a c-href="projects_url" class="muted">← All projects</a>
            <h1 data-testid="project-title">{{ project.name }}</h1>
            <c-if cond="project.description">
              <p class="muted">{{ project.description }}</p>
            </c-if>
          </div>
        </header>
        <section class="members-strip">
          <div class="chip-row" data-testid="project-members">
            <c-for each="membership in members">
              <c-MemberChip
                #c-key="membership.pk"
                c-user="membership.user"
              />
            </c-for>
          </div>
          <a
            c-href="members_url"
            data-testid="project-members-link"
          >Manage members</a>
        </section>
        <c-TaskBoard c-project="project" c-can_edit="can_edit" />
      </c-PageLayout>
    """

    css = """
      .members-strip {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: var(--gap);
        margin-bottom: 1rem;
      }
    """


class EditTaskIn:
    task_id: int


class TaskBoard(Component):
    citry = citry_app

    class Kwargs:
        project: Project
        can_edit: bool
        # The #c-key of the form in the dialog. new_task and edit_task pass a
        # new key each time, so the form starts fresh (empty inputs, no old
        # errors). Empty means the dialog holds no form.
        form_key: str = ""
        # The task the form edits; None for a new task.
        form_task: Task | None = None

    class Slots:
        pass

    class State:
        project_id: int
        # `_model = ()` lets the browser write no State field, so it cannot
        # change the project the guard checks.
        _model = ()

    class Events(EventsBase[State]):
        def _context(self) -> ProjectAccess:
            return project_access(self.request, self.state.project_id)

        def _guard(self) -> EventError | None:
            return owners_only(self.context)

        def new_task(self, context: ProjectAccess):
            return [
                _board(context, open_form=True),
                actions.Dispatch("TaskBoard:open-dialog", {}),
            ]

        def edit_task(self, data: EditTaskIn, context: ProjectAccess):
            task = context.project.tasks.filter(pk=data.task_id).first()
            if task is None:
                raise EventError("This task no longer exists.", status=404)
            return [
                _board(context, open_form=True, form_task=task),
                actions.Dispatch("TaskBoard:open-dialog", {}),
            ]

        # Reading the list is open to every member, so this handler skips the
        # owners-only _guard. _context still answers 404 to a non-member.
        @event(component_guard=False)
        def refresh(self, context: ProjectAccess):
            return _board(context)

    def state_data(self, kwargs: Kwargs, slots: Slots) -> dict[str, Any]:
        return {"project_id": kwargs.project.pk}

    def template_data(self, kwargs: Kwargs, slots: Slots) -> dict[str, Any]:
        project = kwargs.project
        return {
            "project": project,
            "can_edit": kwargs.can_edit,
            "tasks": list(rules.tasks_for(project)),
            "open_task_count": rules.open_task_count(project),
            "form_key": kwargs.form_key,
            "form_task": kwargs.form_task,
        }

    template = """
      <section class="task-board">
        <div class="board-head">
          <span
            class="open-count"
            data-testid="open-task-count"
          >{{ open_task_count }} open</span>
          <c-if cond="can_edit">
            <button
              type="button"
              class="button button-primary"
              :disabled="$loading()"
              @c-click="new_task"
              data-testid="task-new"
            >New task</button>
          </c-if>
        </div>
        <p
          class="form-error"
          role="alert"
          v-show="$error()"
          v-text="$error()?.message || ''"
        ></p>
        <c-if cond="tasks">
          <ul class="task-list">
            <c-for each="task in tasks">
              <c-TaskRow
                #c-key="task.pk"
                c-task="task"
                c-can_edit="can_edit"
                @c-edit="edit_task({task_id: $event})"
              />
            </c-for>
          </ul>
        </c-if>
        <c-else>
          <p class="empty" data-testid="task-list-empty">No tasks yet.</p>
        </c-else>
        <c-if cond="can_edit">
          <dialog
            ref="dialog"
            class="dialog"
            aria-labelledby="task-dialog-title"
            data-testid="task-dialog"
            @TaskEditor:changed="taskChanged"
          >
            <c-if cond="form_key">
              <c-TaskEditor
                #c-key="form_key"
                c-project="project"
                c-task="form_task"
                @close="closeDialog"
              />
            </c-if>
          </dialog>
        </c-if>
      </section>
    """

    js = """
      $component({
        methods: {
          closeDialog() {
            this.$refs.dialog.close();
          },
          // A task was saved or deleted: close the dialog and draw the list
          // and the open count again. A failed refresh shows in $error().
          taskChanged() {
            this.closeDialog();
            this.$sendEvent('refresh').catch(() => {});
          },
        },
        onServerRender({ component, onEvent }) {
          // new_task and edit_task put a fresh form in the dialog first,
          // then dispatch this, so the form is there when the dialog opens.
          onEvent('TaskBoard:open-dialog', () => {
            const dialog = component.$refs.dialog;
            if (!dialog.open) {
              dialog.showModal();
            }
          });
        },
      });
    """

    css = """
      .board-head {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: var(--gap);
        margin-bottom: 1rem;
      }

      .task-list {
        margin: 0;
        padding: 0;
        list-style: none;
        background: var(--surface);
        border: 1px solid var(--border);
        border-radius: var(--radius);
      }

      .dialog {
        width: min(32rem, 100% - 2rem);
        max-height: calc(100vh - 2rem);
        padding: 1.25rem;
        color: var(--text);
        background: var(--surface);
        border: none;
        border-radius: var(--radius);
      }

      .dialog::backdrop {
        background: rgb(15 20 30 / 45%);
      }
    """


def _board(
    access: ProjectAccess, *, open_form: bool = False, form_task: Task | None = None
) -> CitryElement:
    """The board as each TaskBoard event draws it again.

    Every event that renders the board builds it here, so a value the board
    needs on each render is passed in one place. `open_form` puts a fresh
    form in the dialog; `form_task` is the task it edits (None for a new one).
    """
    return TaskBoard(
        project=access.project,
        can_edit=access.can_edit,
        form_key=uuid.uuid4().hex if open_form else "",
        form_task=form_task,
    )


class TaskRow(Component):
    citry = citry_app

    class Kwargs:
        task: Task
        can_edit: bool

    class Slots:
        pass

    def template_data(self, kwargs: Kwargs, slots: Slots) -> dict[str, Any]:
        task = kwargs.task
        return {
            "task": task,
            "can_edit": kwargs.can_edit,
            "row_class": "task-row" if task.is_open else "task-row task-done",
            "due": task.due_date.isoformat() if task.due_date else "",
            "overdue": task.is_overdue(),
        }

    def js_data(self, kwargs: Kwargs, slots: Slots) -> dict[str, Any]:
        return {"taskId": kwargs.task.pk}

    template = """
      <li c-class="row_class" data-testid="task-row">
        <div class="task-main">
          <button
            type="button"
            class="task-toggle"
            :aria-expanded="expanded"
            @click="expanded = !expanded"
            aria-label="Show details"
            data-testid="task-toggle"
          >▸</button>
          <span class="task-title" data-testid="task-title">{{ task.title }}</span>
          <c-StatusBadge c-task="task" />
          <c-PriorityBadge c-task="task" />
          <c-if cond="task.assignee">
            <c-MemberChip c-user="task.assignee" />
          </c-if>
          <c-else>
            <span class="muted" data-testid="task-unassigned">Unassigned</span>
          </c-else>
          <c-if cond="due">
            <span class="task-due" data-testid="task-due">{{ due }}</span>
          </c-if>
          <c-if cond="overdue">
            <span
              class="badge badge-overdue"
              data-testid="task-overdue"
            >Overdue</span>
          </c-if>
          <c-if cond="can_edit">
            <button
              type="button"
              class="button button-quiet"
              @click="$emit('edit', taskId)"
              data-testid="task-edit"
            >Edit</button>
          </c-if>
        </div>
        <div
          class="task-details"
          v-show="expanded"
          v-cloak
          data-testid="task-details"
        >
          <c-if cond="task.description">{{ task.description }}</c-if>
          <c-else><span class="muted">No description.</span></c-else>
        </div>
      </li>
    """

    js = """
      $component({
        emits: ['edit'],
        data() {
          // Browser-only: showing the description needs no request.
          return { expanded: false };
        },
      });
    """

    css = """
      .task-row {
        padding: 0.6rem 0.8rem;
        border-bottom: 1px solid var(--border);
      }

      .task-row:last-child {
        border-bottom: none;
      }

      .task-main {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 0.6rem;
      }

      .task-title {
        flex: 1 1 12rem;
        font-weight: 500;
      }

      .task-done .task-title {
        color: var(--muted);
        text-decoration: line-through;
      }

      .task-toggle {
        border: none;
        background: none;
        cursor: pointer;
      }

      .task-toggle[aria-expanded="true"] {
        transform: rotate(90deg);
      }

      .task-details {
        padding: 0.5rem 0 0 2rem;
        color: var(--muted);
        white-space: pre-line;
      }

      .task-due {
        font-variant-numeric: tabular-nums;
      }

      .badge-overdue {
        color: var(--accent-text);
        background: var(--danger);
      }
    """


@dataclass
class TaskIn:
    """The fields the task form sends, as text. TaskForm checks them."""

    title: str
    status: str
    priority: str
    description: str = ""
    assignee: str = ""
    due_date: str = ""


class TaskEditor(Component):
    citry = citry_app

    class Kwargs:
        project: Project
        # None for a new task.
        task: Task | None = None

    class Slots:
        pass

    class State:
        project_id: int
        task_id: int | None = None
        # `_model = ()` lets the browser write no State field, so it cannot
        # change which project or task the form saves.
        _model = ()

    class Events(EventsBase[State]):
        def _context(self) -> ProjectAccess:
            return project_access(self.request, self.state.project_id)

        def _guard(self) -> EventError | None:
            return owners_only(self.context)

        def save(self, data: TaskIn, state: TaskEditor.State, context: ProjectAccess):
            task = _task_in(context.project, state.task_id)
            form = TaskForm(asdict(data), project=context.project, instance=task)
            if not form.is_valid():
                raise EventError(
                    "Please fix the errors below.", fields=field_errors(form)
                )
            form.save()
            return actions.Dispatch("TaskEditor:changed", {})

        def delete(self, state: TaskEditor.State, context: ProjectAccess):
            task = _task_in(context.project, state.task_id)
            if task is None:
                raise EventError("This task has not been saved yet.", status=404)
            task.delete()
            return actions.Dispatch("TaskEditor:changed", {})

    def state_data(self, kwargs: Kwargs, slots: Slots) -> dict[str, Any]:
        task = kwargs.task
        return {
            "project_id": kwargs.project.pk,
            "task_id": task.pk if task else None,
        }

    def template_data(self, kwargs: Kwargs, slots: Slots) -> dict[str, Any]:
        # A new task starts as "To do", "Medium", unassigned, with no due date.
        task = kwargs.task or Task(project=kwargs.project)
        return {
            "is_new": kwargs.task is None,
            "task": task,
            "status_choices": Task.Status.choices,
            "priority_choices": Task.Priority.choices,
            "assignees": [
                (membership.user.pk, rules.display_name(membership.user))
                for membership in rules.members_of(kwargs.project)
            ],
            "due_date": task.due_date.isoformat() if task.due_date else "",
        }

    def js_data(self, kwargs: Kwargs, slots: Slots) -> dict[str, Any]:
        return {"title": kwargs.task.title if kwargs.task else ""}

    template = """
      <form
        ref="form"
        class="task-form"
        @c-submit.prevent="save"
      >
        <h2 id="task-dialog-title">
          <c-if cond="is_new">New task</c-if>
          <c-else>Edit task</c-else>
        </h2>
        <p
          class="form-error"
          role="alert"
          v-show="formError()"
          v-text="formError()"
        ></p>
        <c-FormField
          c-label="'Title'"
          c-control_id="'task-title'"
          c-error_testid="'task-error-title'"
          :error="fieldError('title')"
        >
          <input
            id="task-title"
            name="title"
            c-value="task.title"
            required
            maxlength="120"
            autofocus
            data-testid="task-field-title"
          />
        </c-FormField>
        <c-FormField
          c-label="'Description'"
          c-control_id="'task-description'"
          c-error_testid="'task-error-description'"
          :error="fieldError('description')"
        >
          <textarea
            id="task-description"
            name="description"
            rows="3"
            data-testid="task-field-description"
          >{{ task.description }}</textarea>
        </c-FormField>
        <c-FormField
          c-label="'Status'"
          c-control_id="'task-status'"
          c-error_testid="'task-error-status'"
          :error="fieldError('status')"
        >
          <select
            id="task-status"
            name="status"
            data-testid="task-field-status"
          >
            <c-for each="value, label in status_choices">
              <option
                c-value="value"
                c-selected="value == task.status"
              >{{ label }}</option>
            </c-for>
          </select>
        </c-FormField>
        <c-FormField
          c-label="'Priority'"
          c-control_id="'task-priority'"
          c-error_testid="'task-error-priority'"
          :error="fieldError('priority')"
        >
          <select
            id="task-priority"
            name="priority"
            data-testid="task-field-priority"
          >
            <c-for each="value, label in priority_choices">
              <option
                c-value="value"
                c-selected="value == task.priority"
              >{{ label }}</option>
            </c-for>
          </select>
        </c-FormField>
        <c-FormField
          c-label="'Assignee'"
          c-control_id="'task-assignee'"
          c-error_testid="'task-error-assignee'"
          :error="fieldError('assignee')"
        >
          <select
            id="task-assignee"
            name="assignee"
            data-testid="task-field-assignee"
          >
            <option value="">Unassigned</option>
            <c-for each="user_id, name in assignees">
              <option
                c-value="user_id"
                c-selected="user_id == task.assignee_id"
              >{{ name }}</option>
            </c-for>
          </select>
        </c-FormField>
        <c-FormField
          c-label="'Due date'"
          c-control_id="'task-due-date'"
          c-error_testid="'task-error-due_date'"
          :error="fieldError('due_date')"
        >
          <input
            id="task-due-date"
            type="date"
            name="due_date"
            c-value="due_date"
            data-testid="task-field-due_date"
          />
        </c-FormField>
        <div class="dialog-actions">
          <c-if cond="not is_new">
            <button
              type="button"
              class="button button-danger"
              :disabled="$loading()"
              @click="deleteTask"
              data-testid="task-delete"
            >Delete</button>
          </c-if>
          <button
            type="button"
            class="button button-quiet"
            @click="$emit('close')"
            data-testid="task-cancel"
          >Cancel</button>
          <button
            type="submit"
            class="button button-primary"
            :disabled="$loading()"
            data-testid="task-save"
          >Save</button>
        </div>
      </form>
    """

    js = """
      $component({
        emits: ['close'],
        computed: {
          saveError() {
            return this.$error('save');
          },
        },
        watch: {
          // After a failed save, move focus to the first field with an error,
          // once the errors are on the page, so the person can fix it.
          saveError(error) {
            if (error) {
              this.$nextTick(() => {
                this.$refs.form
                  .querySelector('.field-invalid :is(input, select, textarea)')
                  ?.focus();
              });
            }
          },
        },
        methods: {
          fieldError(name) {
            return this.$error('save')?.fieldErrors?.[name] || '';
          },
          // An error that is not about one field, such as a refused call.
          formError() {
            const error = this.$error();
            if (!error) {
              return '';
            }
            const fields = error.fieldErrors || {};
            return fields.__all__ || error.message;
          },
          async deleteTask() {
            if (!window.confirm(`Delete the task “${this.title}”?`)) {
              return;
            }
            try {
              await this.$sendEvent('delete');
            } catch {
              // The error is in $error('delete'), which formError() shows.
            }
          },
        },
      });
    """

    css = """
      .dialog-actions {
        display: flex;
        justify-content: flex-end;
        gap: 0.5rem;
      }
    """


def _task_in(project: Project, task_id: int | None) -> Task | None:
    """The project's task with this id; None for a new task."""
    if task_id is None:
        return None
    task = project.tasks.filter(pk=task_id).first()
    if task is None:
        raise EventError("This task no longer exists.", status=404)
    return task
