"""The members page.

- MembersPage is the page the view renders.
- MemberSection holds the member list and the "Add a member" form. Its
  events add and remove members, then render the section again.
- MemberRow is one member. Its "Remove" button asks for confirmation and
  tells the section which membership to remove.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from citry import Component
from citry import Events as EventsBase
from citry.ext.events import EventError, actions
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.urls import reverse

from tracker import rules
from tracker.access import ProjectAccess, owners_only, project_access
from tracker.citry_app import citry_app
from tracker.forms import MembershipForm, field_errors
from tracker.models import Membership, Project, Role


class MembersPage(Component):
    citry = citry_app

    class Kwargs:
        user: User
        csrf_token: str
        project: Project
        can_edit: bool

    class Slots:
        pass

    def template_data(self, kwargs: Kwargs, slots: Slots) -> dict[str, Any]:
        return {
            "user": kwargs.user,
            "csrf_token": kwargs.csrf_token,
            "project": kwargs.project,
            "can_edit": kwargs.can_edit,
            "title": f"Members · {kwargs.project.name}",
        }

    template = """
      <c-PageLayout
        c-title="title"
        c-user="user"
        c-csrf_token="csrf_token"
      >
        <header class="page-head">
          <div>
            <a
              c-href="project.get_absolute_url()"
              class="muted"
              data-testid="members-back"
            >← {{ project.name }}</a>
            <h1>Members</h1>
          </div>
        </header>
        <c-MemberSection c-project="project" c-can_edit="can_edit" />
      </c-PageLayout>
    """


@dataclass
class MemberIn:
    """The fields the add form sends, as text. MembershipForm checks them."""

    user: str = ""
    role: str = ""


class RemoveMemberIn:
    membership_id: int


class MemberSection(Component):
    citry = citry_app

    class Kwargs:
        project: Project
        can_edit: bool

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

        def add(self, data: MemberIn, context: ProjectAccess):
            form = MembershipForm(asdict(data), project=context.project)
            if not form.is_valid():
                raise EventError(
                    "Please fix the errors below.", fields=field_errors(form)
                )
            form.save()
            return [
                MemberSection(project=context.project, can_edit=True),
                actions.Dispatch("MemberSection:added", {}),
            ]

        def remove(self, data: RemoveMemberIn, context: ProjectAccess):
            membership = context.project.memberships.filter(
                pk=data.membership_id
            ).first()
            if membership is None:
                raise EventError("This person is no longer a member.", status=404)
            try:
                rules.remove_member(membership)
            except ValidationError as exc:
                raise EventError(" ".join(exc.messages)) from None
            if membership.user_id == context.user.pk:
                # Owners who remove themselves can no longer see the project.
                return actions.Redirect(reverse("tracker:project_list"))
            return MemberSection(project=context.project, can_edit=True)

    def state_data(self, kwargs: Kwargs, slots: Slots) -> dict[str, Any]:
        return {"project_id": kwargs.project.pk}

    def template_data(self, kwargs: Kwargs, slots: Slots) -> dict[str, Any]:
        project = kwargs.project
        return {
            "project": project,
            "can_edit": kwargs.can_edit,
            "memberships": list(rules.members_of(project)),
            "candidates": [
                (user.pk, rules.display_name(user))
                for user in rules.users_not_in(project)
            ],
            "role_choices": Role.choices,
            "default_role": Role.VIEWER,
        }

    template = """
      <section class="member-section">
        <p
          class="form-error"
          role="alert"
          v-show="message"
          v-text="message"
          data-testid="member-error-form"
        ></p>
        <ul class="member-list">
          <c-for each="membership in memberships">
            <c-MemberRow
              #c-key="membership.pk"
              c-membership="membership"
              c-project="project"
              c-can_edit="can_edit"
              @c-remove="remove({membership_id: $event})"
            />
          </c-for>
        </ul>
        <c-if cond="can_edit">
          <form
            ref="addForm"
            class="card member-form"
            @c-submit.prevent="add"
            data-testid="member-form"
          >
            <h2>Add a member</h2>
            <c-if cond="candidates">
              <c-FormField
                c-label="'Person'"
                c-control_id="'member-user'"
                c-error_testid="'member-error-user'"
                :error="$error('add')?.fieldErrors?.user || ''"
              >
                <select
                  id="member-user"
                  name="user"
                  required
                  data-testid="member-field-user"
                >
                  <option value="">---------</option>
                  <c-for each="user_id, name in candidates">
                    <option c-value="user_id">{{ name }}</option>
                  </c-for>
                </select>
              </c-FormField>
              <c-FormField
                c-label="'Role'"
                c-control_id="'member-role'"
                c-error_testid="'member-error-role'"
                :error="$error('add')?.fieldErrors?.role || ''"
              >
                <select
                  id="member-role"
                  name="role"
                  data-testid="member-field-role"
                >
                  <c-for each="value, label in role_choices">
                    <option
                      c-value="value"
                      c-selected="value == default_role"
                    >{{ label }}</option>
                  </c-for>
                </select>
              </c-FormField>
              <button
                type="submit"
                class="button button-primary"
                :disabled="$loading('add')"
                data-testid="member-add"
              >Add member</button>
            </c-if>
            <c-else>
              <p class="muted" data-testid="member-form-empty">
                Everyone is already a member.
              </p>
            </c-else>
          </form>
        </c-if>
      </section>
    """

    js = """
      $component({
        data() {
          return { message: '' };
        },
        computed: {
          latestError() {
            return this.$error();
          },
        },
        watch: {
          // A failed add or remove draws nothing again, so show its message
          // here. An error about one field shows next to that field instead.
          latestError(error) {
            const fields = error?.fieldErrors || {};
            const onAField = Object.keys(fields).some((name) => name !== '__all__');
            this.message = error && !onAField ? fields.__all__ || error.message : '';
          },
        },
        onServerRender({ component, onEvent }) {
          // A successful add or remove draws the section again, so an older
          // message no longer applies.
          component.message = '';
          // After a successful add the form starts empty again.
          onEvent('MemberSection:added', () => {
            component.$refs.addForm?.reset();
          });
        },
      });
    """

    css = """
      .member-list {
        margin: 0;
        padding: 0;
        list-style: none;
        background: var(--surface);
        border: 1px solid var(--border);
        border-radius: var(--radius);
      }

      .member-form {
        margin-top: 1rem;
      }
    """


class MemberRow(Component):
    citry = citry_app

    class Kwargs:
        membership: Membership
        project: Project
        can_edit: bool

    class Slots:
        pass

    def template_data(self, kwargs: Kwargs, slots: Slots) -> dict[str, Any]:
        return {"membership": kwargs.membership, "can_edit": kwargs.can_edit}

    def js_data(self, kwargs: Kwargs, slots: Slots) -> dict[str, Any]:
        membership = kwargs.membership
        return {
            "membershipId": membership.pk,
            "name": rules.display_name(membership.user),
            "projectName": kwargs.project.name,
        }

    template = """
      <li class="member-row" data-testid="member-row">
        <c-MemberChip c-user="membership.user" />
        <c-RoleBadge c-role="membership.role" />
        <c-if cond="can_edit">
          <button
            type="button"
            class="button button-quiet"
            @click="confirmRemove"
            data-testid="member-remove"
          >Remove</button>
        </c-if>
      </li>
    """

    js = """
      $component({
        emits: ['remove'],
        methods: {
          confirmRemove() {
            const question = `Remove ${this.name} from ${this.projectName}?`;
            if (window.confirm(question)) {
              this.$emit('remove', this.membershipId);
            }
          },
        },
      });
    """

    css = """
      .member-row {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 0.6rem;
        padding: 0.6rem 0.8rem;
        border-bottom: 1px solid var(--border);
      }

      .member-row:last-child {
        border-bottom: none;
      }
    """
