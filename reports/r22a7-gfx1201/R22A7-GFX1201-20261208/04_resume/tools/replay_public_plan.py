"""Run the archived coordinator with the SHA256 of its published, path-redacted plan."""
import resume_coordinator_v1 as coordinator


if __name__ == "__main__":
    # The historical coordinator checks this digest and the original auditor digest before launching any case.
    coordinator.PLAN_SHA256 = "64803e92b8ce310d9c6489625a0f8a6fdd31592b846a0dcdf0cb4f8a5724a7c1"
    raise SystemExit(coordinator.main())
