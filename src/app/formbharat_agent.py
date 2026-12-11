"""FormBharat Agent — thin orchestration over existing tools.

Does not replace BrowserSession, Universal Engine, or SafetyController.
Does not fill OTP, CAPTCHA, password, payment, or final submit.
Does not invent missing profile, eligibility, or official facts.
"""

import time

from app.form_workflow import WorkflowSession
from app.model_provider import ModelProvider, default_provider


PROTECTED_ACTIONS = frozenset({
    "otp", "captcha", "password", "payment", "final_submit", "consent_override",
})

GOALS = frozenset({
    "status",
    "list_vacancies",
    "get_vacancy",
    "check_eligibility",
    "profile_bundle",
    "plan_page",
    "autofill",
    "list_applications",
    "get_application",
    "create_application",
    "complete",
    "understand_form",
    "prepare_application",
    "fill_application",
    "verify_application",
    "next_step",
    "agent_cycle",
})


def _ok(goal, data=None, **extra):
    payload = {
        "success": True,
        "goal": goal,
        "agent": "FormBharatAgent",
        "data": data if data is not None else {},
    }
    payload.update(extra)
    return payload


def _fail(goal, error, code="error", **extra):
    payload = {
        "success": False,
        "goal": goal,
        "agent": "FormBharatAgent",
        "error": str(error),
        "code": code,
        "data": {},
    }
    payload.update(extra)
    return payload


class FormBharatAgent:
    """Central facade. Each goal calls one existing module path."""

    def __init__(self, provider=None, workflow=None):
        self.provider = provider if provider is not None else default_provider()
        self.workflow = workflow if workflow is not None else WorkflowSession()
        self.usage = {
            "model_calls": 0,
            "model_errors": 0,
            "last_model_error": "",
            "goals": [],
        }
        self.created_at = time.time()

    def status(self):
        return _ok(
            "status",
            {
                "provider": getattr(self.provider, "name", "unknown"),
                "provider_available": bool(self.provider.available()),
                "model_calls": int(self.usage["model_calls"]),
                "model_errors": int(self.usage["model_errors"]),
                "last_model_error": self.usage["last_model_error"],
                "workflow_pages": len(getattr(self.workflow, "pages", []) or []),
                "protected_actions": sorted(PROTECTED_ACTIONS),
                "safety": "python_authoritative",
                "universal_engine": "browser.apply_ai_guide + form_workflow.plan_page",
                # Key present ≠ Gemini succeeded. Operators must check model_calls/errors.
                "reasoning_configured": (
                    "gemini_when_available" if self.provider.available() else "rules_only"
                ),
                "reasoning": (
                    "gemini_when_available" if self.provider.available() else "rules_fallback"
                ),
            },
        )

    def run(self, goal, **kwargs):
        name = str(goal or "").strip().lower()
        if name in PROTECTED_ACTIONS:
            return _fail(
                name,
                "This action stays under user control",
                code="user_controlled",
            )
        if name not in GOALS:
            return _fail(name or "unknown", "Unsupported goal", code="unknown_goal")
        self.usage["goals"].append(name)
        try:
            handler = getattr(self, f"_goal_{name}", None)
            if handler is None:
                return _fail(name, "Goal handler missing", code="missing_handler")
            return handler(**kwargs)
        except Exception as error:
            return _fail(name, error, code="exception")

    # --- goals -----------------------------------------------------------

    def _goal_status(self, **_kwargs):
        return self.status()

    def _goal_list_vacancies(self, category=None, status=None, **_kwargs):
        from app.vacancy import list_vacancies

        rows = list_vacancies(category=category, status=status)
        return _ok("list_vacancies", {"vacancies": rows, "count": len(rows or [])})

    def _goal_get_vacancy(self, vacancy_id=None, **_kwargs):
        from app.vacancy import get_vacancy

        if vacancy_id is None:
            return _fail("get_vacancy", "vacancy_id is required", code="bad_request")
        vacancy = get_vacancy(int(vacancy_id))
        if vacancy is None:
            return _fail("get_vacancy", "vacancy not found", code="not_found")
        return _ok("get_vacancy", {"vacancy": vacancy})

    def _goal_check_eligibility(self, vacancy_id=None, profile_id=None, vacancy=None, **_kwargs):
        from app.eligibility import assess_eligibility
        from app.vacancy import get_vacancy

        if vacancy is None:
            if vacancy_id is None:
                return _fail("check_eligibility", "vacancy_id is required", code="bad_request")
            vacancy = get_vacancy(int(vacancy_id))
        if not isinstance(vacancy, dict):
            return _fail("check_eligibility", "vacancy not found", code="not_found")
        profile = self._verified_profile(profile_id)
        if profile is None:
            return _fail(
                "check_eligibility",
                "verified profile is required",
                code="profile_required",
            )
        result = assess_eligibility(vacancy, profile)
        return _ok("check_eligibility", {"eligibility": result, "profile_id": int(profile_id)})

    def _goal_profile_bundle(self, profile_id=None, **_kwargs):
        if profile_id is None:
            return _fail("profile_bundle", "profile_id is required", code="bad_request")
        selected = int(profile_id)
        profile = self._verified_profile(selected)
        documents = []
        try:
            from app.document_vault import verified_documents_for_profile

            documents = verified_documents_for_profile(selected) or []
        except Exception:
            documents = []
        return _ok(
            "profile_bundle",
            {
                "profile_id": selected,
                "verified": profile is not None,
                "profile_keys": sorted(profile.keys()) if isinstance(profile, dict) else [],
                "document_count": len(documents),
                # Never return raw PII values through the agent API surface.
                "has_profile": isinstance(profile, dict) and bool(profile),
            },
        )

    def _goal_plan_page(
        self,
        observation=None,
        profile_id=None,
        profile=None,
        documents=None,
        board_context=None,
        registration_identity=None,
        use_model_proposer=None,
        **_kwargs,
    ):
        from app.form_workflow import plan_page

        if not isinstance(observation, dict):
            return _fail("plan_page", "observation dict is required", code="bad_request")
        fill_profile = profile
        if fill_profile is None and profile_id is not None:
            fill_profile = self._verified_profile(profile_id)
        # AI-first default: use ModelProvider for unmapped fields when available.
        # Callers may pass use_model_proposer=False to force rules-only.
        if use_model_proposer is None:
            use_model_proposer = bool(self.provider.available())
        calls_before = int(self.usage.get("model_calls") or 0)
        proposer = None
        if use_model_proposer and self.provider.available():
            from app.agent_brain import field_proposer

            proposer = field_proposer(self.provider, usage=self.usage)
        plan = plan_page(
            observation,
            profile=fill_profile,
            documents=documents,
            session=self.workflow,
            proposer=proposer,
            board_context=board_context,
            registration_identity=registration_identity,
        )
        stop = str((plan or {}).get("stop") or "")
        calls_after = int(self.usage.get("model_calls") or 0)
        model_calls_this_goal = max(0, calls_after - calls_before) if use_model_proposer else 0
        return _ok(
            "plan_page",
            {
                "plan": plan,
                "stop": stop,
                "user_handoff": stop in {"protected", "user_handoff"} or "otp" in stop or "captcha" in stop,
                "model_proposer_wired": bool(proposer),
                # True only when the model was actually invoked during this plan.
                "provider_used": model_calls_this_goal > 0,
            },
        )

    def _goal_autofill(
        self,
        profile_id=None,
        url=None,
        sessions=None,
        browser_factory=None,
        reread=False,
        learner_choice=None,
        application_id=None,
        vacancy_id=None,
        form_key="",
        field_answers=None,
        **_kwargs,
    ):
        """Drive the existing local-assist / BrowserSession path. No new browser."""
        if profile_id is None:
            return _fail("autofill", "profile_id is required", code="bad_request")
        if not url and not reread:
            return _fail("autofill", "url is required unless reread=True", code="bad_request")
        if sessions is None or browser_factory is None:
            return _fail(
                "autofill",
                "sessions and browser_factory are required (use Flask local-assist wiring)",
                code="wiring_required",
            )
        from app.rendered_assist import run_local_assist

        payload = {
            "profile_id": int(profile_id),
            "url": url or "",
            "action": "reread" if reread else "open",
            "application_id": application_id,
            "vacancy_id": vacancy_id,
            "form_key": form_key or "",
        }
        if learner_choice:
            payload["learner_choice"] = learner_choice
        if field_answers:
            payload["field_answers"] = field_answers
        try:
            result = run_local_assist(payload, sessions, browser_factory)
        except Exception as error:
            return _fail("autofill", error, code="autofill_failed")
        if not isinstance(result, dict):
            return _fail("autofill", "unexpected assist result", code="autofill_failed")
        # Never claim submit; existing assist always sets submitted False.
        result = dict(result)
        result["submitted"] = False
        result["agent"] = "FormBharatAgent"
        result["safety"] = {
            "otp": "user_controlled",
            "captcha": "user_controlled",
            "payment": "user_controlled",
            "final_submit": "user_controlled",
        }
        return _ok("autofill", result, submitted=False)

    def _goal_list_applications(self, profile_id=None, status=None, **_kwargs):
        from app.application_tracker import list_applications

        if profile_id is None:
            return _fail("list_applications", "profile_id is required", code="bad_request")
        rows = list_applications(int(profile_id), status=status)
        return _ok("list_applications", {"applications": rows, "count": len(rows or [])})

    def _goal_get_application(self, application_id=None, **_kwargs):
        from app.application_tracker import get_application

        if application_id is None:
            return _fail("get_application", "application_id is required", code="bad_request")
        row = get_application(int(application_id))
        if row is None:
            return _fail("get_application", "application not found", code="not_found")
        return _ok("get_application", {"application": row})

    def _goal_create_application(
        self,
        profile_id=None,
        title=None,
        organization="",
        vacancy_id=None,
        status="draft",
        note="",
        **_kwargs,
    ):
        from app.application_tracker import create_application

        if profile_id is None or not str(title or "").strip():
            return _fail(
                "create_application",
                "profile_id and title are required",
                code="bad_request",
            )
        if str(status or "") == "submitted":
            return _fail(
                "create_application",
                "submitted status requires explicit user confirmation",
                code="user_controlled",
            )
        row = create_application(
            int(profile_id),
            str(title).strip(),
            organization=organization or "",
            vacancy_id=vacancy_id,
            status=status or "draft",
            note=note or "",
        )
        return _ok("create_application", {"application": row})

    def _goal_complete(self, prompt=None, model=None, timeout=20, **_kwargs):
        """Raw model text only. Never a browser action."""
        if not str(prompt or "").strip():
            return _fail("complete", "prompt is required", code="bad_request")
        if not self.provider.available():
            return _fail("complete", "model provider unavailable", code="no_model")
        try:
            text = self.provider.complete(prompt, model=model, timeout=timeout)
            self.usage["model_calls"] += 1
            return _ok("complete", {"text": text, "provider": self.provider.name})
        except Exception as error:
            self.usage["model_errors"] += 1
            self.usage["last_model_error"] = str(error) or type(error).__name__
            return _fail("complete", error, code="model_error")

    def _goal_understand_form(self, observation=None, profile_id=None, profile=None, documents=None, user_intent="", ai_required=False, **_kwargs):
        """AI-first page understanding when ModelProvider is available.

        Always builds deterministic page_intelligence evidence. When the
        provider is available, Gemini interprets that evidence. Without a
        model, returns rules-only analysis (or handoff if ai_required).
        """
        if not isinstance(observation, dict):
            return _fail("understand_form", "observation dict is required", code="bad_request")
        fill_profile = profile
        if fill_profile is None and profile_id is not None:
            fill_profile = self._verified_profile(profile_id)

        from app.page_intelligence import analyze_observation

        try:
            python_analysis = analyze_observation(
                observation, profile=fill_profile, documents=documents,
            )
        except TypeError:
            python_analysis = analyze_observation(observation)
        except Exception as error:
            return _fail("understand_form", error, code="analyze_failed")

        if not self.provider.available():
            if ai_required:
                return _fail(
                    "understand_form",
                    "model provider unavailable",
                    code="no_model",
                    handoff=True,
                )
            return _ok(
                "understand_form",
                {
                    "source": "page_intelligence",
                    "provider_used": False,
                    "ai_attempted": False,
                    "ai_ok": False,
                    "analysis": python_analysis if isinstance(python_analysis, dict) else {"raw": python_analysis},
                },
            )

        from app import agent_brain

        understood = agent_brain.understand(
            self.provider,
            observation,
            session=self.workflow,
            profile=fill_profile,
            documents=documents,
            user_intent=user_intent,
            usage=self.usage,
        )
        if not understood.get("ok"):
            if ai_required:
                return _fail(
                    "understand_form",
                    understood.get("error") or "model_unavailable",
                    code="model_error",
                    handoff=True,
                    handoff_reason=understood.get("handoff_reason") or "",
                )
            return _ok(
                "understand_form",
                {
                    "source": "page_intelligence",
                    # Attempted Gemini but rules produced this response — not a Gemini success.
                    "provider_used": False,
                    "ai_attempted": True,
                    "ai_ok": False,
                    "ai_error": understood.get("error") or "",
                    "analysis": python_analysis if isinstance(python_analysis, dict) else {"raw": python_analysis},
                },
            )

        merged = dict(python_analysis) if isinstance(python_analysis, dict) else {}
        merged["ai"] = understood.get("understanding")
        ai_u = understood.get("understanding") or {}
        if ai_u.get("page_purpose") and ai_u.get("page_purpose") != "unknown":
            merged["page_purpose"] = ai_u["page_purpose"]
        merged["ai_field_semantics"] = ai_u.get("field_semantics") or []
        return _ok(
            "understand_form",
            {
                "source": "ai_brain",
                "provider_used": True,
                "ai_attempted": True,
                "ai_ok": True,
                "handoff": bool(understood.get("handoff")),
                "handoff_reason": understood.get("handoff_reason") or "",
                "analysis": merged,
            },
        )

    def _goal_prepare_application(self, profile_id=None, **_kwargs):
        """Profile readiness + document count. No PII values."""
        if profile_id is None:
            return _fail("prepare_application", "profile_id is required", code="bad_request")
        bundle = self._goal_profile_bundle(profile_id=profile_id)
        if not bundle.get("success"):
            return _fail(
                "prepare_application",
                bundle.get("error") or "profile_bundle failed",
                code=bundle.get("code") or "error",
            )
        data = dict(bundle.get("data") or {})
        data["ready"] = bool(data.get("verified") and data.get("has_profile"))
        return _ok("prepare_application", data)

    def _goal_fill_application(self, **kwargs):
        """Delegate to existing autofill (same wiring_required contract)."""
        result = self._goal_autofill(**kwargs)
        if not isinstance(result, dict):
            return _fail("fill_application", "unexpected autofill result", code="autofill_failed")
        # Preserve autofill payload shape but stamp the fill_application goal.
        stamped = dict(result)
        stamped["goal"] = "fill_application"
        return stamped

    def _goal_verify_application(
        self,
        observation=None,
        profile_id=None,
        expected_fills=None,
        **_kwargs,
    ):
        """Semantic readback on provided id→value snapshots. No invented expects."""
        if not isinstance(observation, dict):
            return _fail("verify_application", "observation dict is required", code="bad_request")
        from app.fill_semantics import accept_fill_value, readback_matches

        fields = observation.get("fields") if isinstance(observation.get("fields"), list) else []
        expects = expected_fills if isinstance(expected_fills, dict) else {}
        field_by_id = {}
        for field in fields:
            if not isinstance(field, dict):
                continue
            key = str(field.get("id") or field.get("name") or "").strip()
            if key:
                field_by_id[key] = field

        verified = 0
        mismatched = 0
        skipped = 0

        # Only check ids the caller supplied — never invent expected values.
        if not expects:
            skipped = len(field_by_id)
        else:
            for field_id, expect in expects.items():
                key = str(field_id or "").strip()
                field = field_by_id.get(key)
                if field is None:
                    skipped += 1
                    continue
                if isinstance(expect, dict):
                    expected_value = expect.get("value")
                    profile_key = expect.get("profile_key") or expect.get("key") or ""
                else:
                    expected_value = expect
                    profile_key = ""
                observed = field.get("value")
                if expected_value is None or str(expected_value).strip() == "":
                    skipped += 1
                    continue
                if profile_key:
                    ok, _reason = readback_matches(profile_key, expected_value, observed, field)
                else:
                    # Without a profile key, only confirm observed equals expected textually
                    # after a generic semantic gate on the field shape.
                    ok_sem, _ = accept_fill_value("", observed if observed is not None else expected_value, field)
                    want = " ".join(str(expected_value or "").split()).casefold()
                    got = " ".join(str(observed or "").split()).casefold()
                    ok = bool(ok_sem and got and (got == want or want in got or got in want))
                if ok:
                    verified += 1
                else:
                    mismatched += 1
            # Observation fields not mentioned in expected_fills are skipped.
            for field_id in field_by_id:
                if field_id not in expects:
                    skipped += 1

        return _ok(
            "verify_application",
            {
                "profile_id": int(profile_id) if profile_id is not None else None,
                "verified": verified,
                "mismatched": mismatched,
                "skipped": skipped,
            },
        )

    def _goal_next_step(self, state=None, observation=None, profile_id=None, profile=None, documents=None, user_intent="", ai_required=False, **_kwargs):
        """AI-first next phase when provider + observation available; else rules."""
        from app.agent_planner import next_step as plan_next

        flags = state if isinstance(state, dict) else {}
        rule_step = plan_next(flags)

        fill_profile = profile
        if fill_profile is None and profile_id is not None:
            fill_profile = self._verified_profile(profile_id)

        if isinstance(observation, dict) and self.provider.available():
            from app import agent_brain

            planned = agent_brain.plan(
                self.provider,
                observation,
                session=self.workflow,
                profile=fill_profile,
                documents=documents,
                user_intent=user_intent,
                usage=self.usage,
            )
            if planned.get("ok") and isinstance(planned.get("plan"), dict):
                ai_plan = planned["plan"]
                return _ok(
                    "next_step",
                    {
                        "phase": ai_plan.get("next_phase") or rule_step.get("phase"),
                        "reason": ai_plan.get("replan_reason") or ai_plan.get("handoff_reason") or "ai_plan",
                        "needs_user": bool(ai_plan.get("handoff") or rule_step.get("needs_user")),
                        "protected": bool(rule_step.get("protected")),
                        "source": "ai_brain",
                        "provider_used": True,
                        "actions": ai_plan.get("next_actions") or [],
                        "questions": ai_plan.get("questions") or [],
                        "rule_fallback": rule_step,
                    },
                )
            if ai_required:
                return _fail(
                    "next_step",
                    planned.get("error") or "model_unavailable",
                    code="model_error",
                    handoff=True,
                )

        if ai_required and not self.provider.available():
            return _fail("next_step", "model provider unavailable", code="no_model", handoff=True)

        out = dict(rule_step)
        out["source"] = "agent_planner"
        out["provider_used"] = False
        return _ok("next_step", out)

    def _goal_agent_cycle(
        self,
        observation=None,
        profile_id=None,
        profile=None,
        documents=None,
        user_intent="",
        state=None,
        browser=None,
        ai_required=False,
        board_context=None,
        registration_identity=None,
        act_mode="actions",
        **_kwargs,
    ):
        """Full Observe→Understand→Plan→Validate→Act→Readback→Learn→Re-plan cycle.

        Real App Fill passes the live BrowserSession with act_mode=\"actions\" so
        ACT + DOM readback run inside agent_loop.run_cycle on that same session —
        never a second engine and never apply_ai_guide (avoids recursive fill entry).
        """
        if not isinstance(observation, dict):
            return _fail("agent_cycle", "observation dict is required", code="bad_request")
        from app.agent_loop import run_cycle

        fill_profile = profile
        if fill_profile is None and profile_id is not None:
            fill_profile = self._verified_profile(profile_id)
        cycle = run_cycle(
            self.provider,
            observation,
            session=self.workflow,
            profile=fill_profile,
            documents=documents,
            user_intent=user_intent,
            usage=self.usage,
            browser=browser,
            state=state,
            ai_required=bool(ai_required),
            board_context=board_context,
            registration_identity=registration_identity,
            act_mode=act_mode,
            profile_id=profile_id,
        )
        if not cycle.get("ok") and cycle.get("handoff") and ai_required:
            return _fail(
                "agent_cycle",
                cycle.get("handoff_reason") or "handoff",
                code="handoff",
                handoff=True,
                data=cycle,
            )
        return _ok("agent_cycle", cycle, handoff=bool(cycle.get("handoff")))

    # --- helpers ---------------------------------------------------------

    def _verified_profile(self, profile_id):
        if profile_id is None:
            return None
        try:
            from app.verified_profile import get_verified_profile

            stored = get_verified_profile(int(profile_id))
            return stored if isinstance(stored, dict) else None
        except Exception:
            return None

    def _semantic_ask(self, prompt):
        """Optional proposer for plan_page. Failures return empty — no invent."""
        if not self.provider.available():
            return ""
        try:
            text = self.provider.complete(prompt, timeout=20)
            self.usage["model_calls"] += 1
            return text
        except Exception as error:
            self.usage["model_errors"] += 1
            self.usage["last_model_error"] = str(error) or type(error).__name__
            return ""


def get_agent(app=None):
    """Reuse one agent per Flask app when available."""
    if app is not None:
        agents = app.extensions.setdefault("formbharat_agents", {})
        agent = agents.get("default")
        if isinstance(agent, FormBharatAgent):
            return agent
        agent = FormBharatAgent()
        agents["default"] = agent
        return agent
    return FormBharatAgent()
