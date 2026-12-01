"""Doctor area: patients, assessments (synchronous prediction), confirmed diagnoses, migration requests.

Every endpoint requires the doctor role; ownership of each patient / assessment is checked by the services
(404 for objects of other doctors). No SQL here: routers only translate HTTP <-> services.
"""

import uuid

from fastapi import APIRouter, Depends, Query, Request

from app.api.v1.schemas import AssessmentDetailOut, AssessmentIn, AssessmentOut, ConfirmedDiagnosisIn, DoctorOut, \
    MigrationOut, MigrationRequestIn, PatientIn, PatientOut, identity_of
from app.security.dependencies import request_context, require_role
from app.services.auth import Principal
from app.services.clinical import ClinicalService
from app.services.context import RequestContext
from app.services.migrations import MigrationService

doctor = require_role("doctor")
router = APIRouter(tags=["doctor"], responses={401: {"description": "Not authenticated"},
                                               403: {"description": "Not a doctor"}})
NOT_FOUND = {404: {"description": "Not found (or belonging to another doctor)"}}


def clinical(request: Request) -> ClinicalService:
    return request.app.state.clinical_service


def migrations(request: Request) -> MigrationService:
    return request.app.state.migration_service


Limit = Query(default=50, ge=1, le=100)
Offset = Query(default=0, ge=0, le=100_000)


# --- patients ---
@router.post("/patients", response_model=PatientOut, status_code=201)
async def create_patient(body: PatientIn, ctx: RequestContext = Depends(request_context),
                         p: Principal = Depends(doctor), svc: ClinicalService = Depends(clinical)) -> PatientOut:
    """Creates a patient owned by the calling doctor. The id is the pseudonym; identity data is optional."""
    return PatientOut.of(await svc.create_patient(ctx, p, identity_of(body)))


@router.get("/patients", response_model=list[PatientOut])
async def list_patients(limit: int = Limit, offset: int = Offset, ctx: RequestContext = Depends(request_context),
                        p: Principal = Depends(doctor), svc: ClinicalService = Depends(clinical)) -> list[PatientOut]:
    return [PatientOut.of(v) for v in await svc.list_patients(ctx, p, limit, offset)]


@router.get("/patients/{patient_id}", response_model=PatientOut, responses=NOT_FOUND)
async def get_patient(patient_id: uuid.UUID, ctx: RequestContext = Depends(request_context),
                      p: Principal = Depends(doctor), svc: ClinicalService = Depends(clinical)) -> PatientOut:
    return PatientOut.of(await svc.get_patient(ctx, p, patient_id))


# --- assessments ---
@router.post("/patients/{patient_id}/assessments", response_model=AssessmentOut, status_code=201,
             responses={**NOT_FOUND, 422: {"description": "Invalid record: nothing is stored"}})
async def create_assessment(patient_id: uuid.UUID, body: AssessmentIn,
                            ctx: RequestContext = Depends(request_context), p: Principal = Depends(doctor),
                            svc: ClinicalService = Depends(clinical)) -> AssessmentOut:
    """Stores the test results (all 450 DARWIN features) and returns the prediction synchronously."""
    return AssessmentOut.of(await svc.create_assessment(ctx, p, patient_id, body.vector))


@router.get("/patients/{patient_id}/assessments", response_model=list[AssessmentOut], responses=NOT_FOUND)
async def list_assessments(patient_id: uuid.UUID, limit: int = Limit, offset: int = Offset,
                           ctx: RequestContext = Depends(request_context), p: Principal = Depends(doctor),
                           svc: ClinicalService = Depends(clinical)) -> list[AssessmentOut]:
    return [AssessmentOut.of(v) for v in await svc.list_assessments(ctx, p, patient_id, limit, offset)]


@router.get("/assessments/{assessment_id}", response_model=AssessmentDetailOut, responses=NOT_FOUND)
async def get_assessment(assessment_id: uuid.UUID, ctx: RequestContext = Depends(request_context),
                         p: Principal = Depends(doctor),
                         svc: ClinicalService = Depends(clinical)) -> AssessmentDetailOut:
    """The assessment with its features and prediction."""
    return AssessmentDetailOut.of(await svc.get_assessment(ctx, p, assessment_id))


@router.put("/assessments/{assessment_id}/confirmed-diagnosis", response_model=AssessmentOut, responses=NOT_FOUND)
async def confirm_diagnosis(assessment_id: uuid.UUID, body: ConfirmedDiagnosisIn,
                            ctx: RequestContext = Depends(request_context), p: Principal = Depends(doctor),
                            svc: ClinicalService = Depends(clinical)) -> AssessmentOut:
    """Label confirmed by the physical examination; sending it again corrects it."""
    return AssessmentOut.of(await svc.confirm_diagnosis(ctx, p, assessment_id, body.label))


# --- migrations ---
@router.get("/doctors", response_model=list[DoctorOut])
async def list_doctors(p: Principal = Depends(doctor), svc: MigrationService = Depends(migrations)):
    """Other active doctors (possible destinations of a migration): id and name only."""
    return [DoctorOut.of(d) for d in await svc.list_doctors(p)]


@router.post("/patients/{patient_id}/migration-requests", response_model=MigrationOut, status_code=201,
             responses={**NOT_FOUND, 409: {"description": "A request is already pending"},
                        422: {"description": "Invalid destination doctor"}})
async def request_migration(patient_id: uuid.UUID, body: MigrationRequestIn,
                            ctx: RequestContext = Depends(request_context), p: Principal = Depends(doctor),
                            svc: MigrationService = Depends(migrations)) -> MigrationOut:
    """Asks an administrator to move the patient to another doctor."""
    return MigrationOut.of(await svc.request(ctx, p, patient_id, body.to_doctor_id))


@router.get("/migration-requests", response_model=list[MigrationOut])
async def my_migration_requests(p: Principal = Depends(doctor),
                                svc: MigrationService = Depends(migrations)) -> list[MigrationOut]:
    """Requests made by the calling doctor."""
    return [MigrationOut.of(v) for v in await svc.list_mine(p)]


@router.post("/migration-requests/{request_id}/cancel", response_model=MigrationOut,
             responses={**NOT_FOUND, 409: {"description": "Not pending"}})
async def cancel_migration(request_id: uuid.UUID, ctx: RequestContext = Depends(request_context),
                           p: Principal = Depends(doctor), svc: MigrationService = Depends(migrations)):
    return MigrationOut.of(await svc.cancel(ctx, p, request_id))
