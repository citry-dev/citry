from __future__ import annotations

from typing import Any

from citry import Component
from django.contrib.auth.models import User

from tracker.citry_app import citry_app
from tracker.models import Project


class ProjectListPage(Component):
    """One card per project the person belongs to (see rules.projects_for)."""

    citry = citry_app

    class Kwargs:
        user: User
        csrf_token: str
        # From rules.projects_for(): each project carries open_task_count and
        # its memberships, owners first.
        projects: list[Project]

    class Slots:
        pass

    def template_data(self, kwargs: Kwargs, slots: Slots) -> dict[str, Any]:
        return {
            "user": kwargs.user,
            "csrf_token": kwargs.csrf_token,
            "projects": kwargs.projects,
        }

    template = """
      <c-PageLayout
        c-title="'Projects'"
        c-user="user"
        c-csrf_token="csrf_token"
      >
        <h1>Projects</h1>
        <c-if cond="projects">
          <ul class="project-grid">
            <c-for each="project in projects">
              <li class="card project-card" data-testid="project-card">
                <div class="project-card-head">
                  <a
                    c-href="project.get_absolute_url()"
                    class="project-name"
                    data-testid="project-name"
                  >{{ project.name }}</a>
                  <c-for each="membership in project.memberships.all()">
                    <c-if cond="membership.user_id == user.pk">
                      <c-RoleBadge
                        #c-key="membership.pk"
                        c-role="membership.role"
                      />
                    </c-if>
                  </c-for>
                </div>
                <c-if cond="project.description">
                  <p class="muted">{{ project.description }}</p>
                </c-if>
                <p
                  class="open-count"
                  data-testid="project-open-count"
                >{{ project.open_task_count }} open</p>
                <div class="chip-row" aria-label="Members">
                  <c-for each="membership in project.memberships.all()">
                    <c-MemberChip
                      #c-key="membership.pk"
                      c-user="membership.user"
                    />
                  </c-for>
                </div>
              </li>
            </c-for>
          </ul>
        </c-if>
        <c-else>
          <p class="empty" data-testid="project-list-empty">
            You are not a member of any project yet.
          </p>
        </c-else>
      </c-PageLayout>
    """

    css = """
      .project-grid {
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(18rem, 1fr));
        gap: 1rem;
        padding: 0;
        list-style: none;
      }

      .project-card-head {
        display: flex;
        align-items: center;
        justify-content: space-between;
      }

      .project-name {
        font-size: 1.1rem;
        font-weight: 600;
      }
    """
