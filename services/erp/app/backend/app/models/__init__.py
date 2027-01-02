from app.models.tenant import Tenant
from app.models.user import User
from app.models.task import Task
from app.models.person import Person
from app.models.company import Company
from app.models.tag import Tag, ContactTag
from app.models.relationship import Relationship
from app.models.crm_note import CrmNote
from app.models.kb_link import KbLink
from app.models.kb_topic_override import KbTopicOverride
from app.models.invoice import Invoice, InvoiceLineItem
from app.models.invoice_revision import InvoiceRevision
from app.models.app_setting import AppSetting
from app.models.incoming_invoice import IncomingInvoice
from app.models.expense import ExpenseCategory
from app.models.bank_transaction import BankTransactionRaw, LedgerEntry
from app.models.employee import Employee
from app.models.employment_contract import EmploymentContract
from app.models.employee_document import EmployeeDocument
from app.models.communication_log import CommunicationLog
from app.models.leave_type import LeaveType
from app.models.leave_policy import LeavePolicy
from app.models.leave_request import LeaveRequest
from app.models.peak_season import PeakSeason
from app.models.annual_review import AnnualReview
from app.models.thirteenth_cheque import ThirteenthChequeDecision
from app.models.staff_inbox import StaffInboxItem
from app.models.proof_of_work_certificate import ProofOfWorkCertificate
from app.models.staff_access_token import StaffAccessToken
from app.models.time_off_credit import TimeOffCredit, TimeOffRedemption
from app.models.property import Property, PropertyFile
from app.models.booking import Booking
from app.models.checklist import ChecklistTemplate, ChecklistTemplateItem, ChecklistItem
from app.models.property_ledger import PropertyLedgerEntry
from app.models.mail import Mail
from app.models.mail_account import MailAccountConfig
from app.models.mail_attachment import MailAttachment
from app.models.mail_block import BlockedSender
from app.models.external_calendar import ExternalCalendar
from app.models.mail_contact_link import MailContactLink
from app.models.guest_message import GuestMessageTemplate, GuestMessageSend
from app.models.inventory import PropertyInventoryItem
from app.models.indemnity import IndemnitySubmission
from app.models.booking_mail import BookingMailImport, PropertyRoomAlias
from app.models.attention import AttentionAlert
from app.models.newsletter_intake import NewsletterIntake
from app.models.dashboard_config import UserDashboardConfig
from app.models.user_permission import UserModulePermission, UserTenantPermission
# Payment (D80) was reachable only through app.services.payments, so it landed in
# SQLModel.metadata by luck of the import chain. user_purge.py scans that metadata
# to find every user reference and imports THIS module to populate it — a table
# missing here is a stamp the purge would not know to clear.
from app.models.payment import Payment
from app.models.accounting_filing import AccountingFiling  # FIN-FILE-1
from app.models.product import Product
from app.models.sale import Sale, SaleLine
from app.models.sale_payment import SalePayment
from app.models.booking_payment import BookingPayLink, BookingPayment
from app.models.rental_payment import (  # RENT-FIN-1
    RentalMailRead, RentalPayment, RentalPaymentAllocation, RentalPaymentLink, RentalPaymentReview,
)
from app.models.rental_document import RentalDocumentRead, RentalDocumentTask, RentalExpectedDocument  # RENT-FIN-2, RENT-FIN-5
from app.models.rental_followup import RentalFollowup  # RENT-FIN-3
from app.models.invoice_bitcoin import InvoiceBitcoinPayment, InvoicePayLink  # INV-BTC-1
from app.models.receipt_link import ReceiptLink
from app.models.api_token import ApiToken
from app.models.messenger import MessengerBinding, MessengerPairingCode
from app.models.assistant_learning import AssistantLearning  # LEARN-1
from app.models.bot_ask import BotAsk
from app.models.bot_draft import BotDraft
from app.models.document_intake import DocumentIntakeFile, DocumentIntakeFolder
from app.models.project import Project
from app.models.ai_config import AiTaskConfig, AiUsageLog, AiModelRate
from app.models.collaboration import (
    Channel,
    ChannelMembership,
    ChannelPost,
    ChannelResource,
)
from app.models.change_log import ChangeLogEntry
from app.models.totp import TotpRecoveryCode, TotpTrustedDevice
from app.models.agent_suggestion import AgentSuggestion
from app.models.onboarding_submission import OnboardingPhoto, OnboardingSubmission
from app.models.deleted_row import DeletedRow
from app.models.competency_task import CompetencyTask
from app.models.marketing import (
    NewsletterChannel,
    NewsletterSubscriber,
    NewsletterSubscription,
)
from app.models.content import (
    ContentAsset,
    ContentItem,
    ContentItemAsset,
    ContentPublication,
)
from app.models.content_interview import ContentInterview, ContentInterviewQuote
from app.models.meeting_recording import MeetingChunk, MeetingRecording
from app.models.whatsapp_message import WhatsAppMessage

__all__ = [
    "Tenant", "User", "Task", "Person", "Company",
    "Tag", "ContactTag", "Relationship", "CrmNote", "KbLink", "KbTopicOverride",
    "Invoice", "InvoiceLineItem", "InvoiceRevision", "AppSetting",
    "IncomingInvoice", "ExpenseCategory", "BankTransactionRaw", "LedgerEntry",
    "Employee", "EmploymentContract", "EmployeeDocument", "CommunicationLog",
    "LeaveType", "LeavePolicy", "LeaveRequest", "PeakSeason",
    "AnnualReview", "ThirteenthChequeDecision", "StaffInboxItem",
    "ProofOfWorkCertificate", "StaffAccessToken",
    "TimeOffCredit", "TimeOffRedemption",
    "Property", "PropertyFile", "Booking",
    "ChecklistTemplate", "ChecklistTemplateItem", "ChecklistItem",
    "PropertyLedgerEntry",
    "Mail", "MailAccountConfig", "MailAttachment", "MailContactLink",
    "GuestMessageTemplate", "GuestMessageSend",
    "PropertyInventoryItem", "IndemnitySubmission", "BookingMailImport",
    "PropertyRoomAlias", "AttentionAlert", "NewsletterIntake",
    "UserDashboardConfig",
    "UserModulePermission", "UserTenantPermission",
    "Payment", "AccountingFiling",
    "Product", "Sale", "SaleLine", "SalePayment", "ReceiptLink",
    "ApiToken",
    "DocumentIntakeFolder", "DocumentIntakeFile",
    "Project",
    "Channel", "ChannelMembership", "ChannelPost", "ChannelResource",
    "AiTaskConfig", "AiUsageLog", "AiModelRate",
    "ChangeLogEntry",
    "TotpRecoveryCode", "TotpTrustedDevice",
    "AgentSuggestion",
    "OnboardingSubmission", "OnboardingPhoto", "CompetencyTask",
    "DeletedRow",
    "NewsletterChannel", "NewsletterSubscriber", "NewsletterSubscription",
    "ContentItem", "ContentPublication", "ContentAsset", "ContentItemAsset",
    "MeetingRecording", "MeetingChunk",
    "ContentInterview", "ContentInterviewQuote",
    "WhatsAppMessage",
    "RentalPayment", "RentalPaymentAllocation", "RentalPaymentLink", "RentalMailRead",
    "RentalPaymentReview",
    "RentalDocumentRead",
    "RentalDocumentTask",
    "RentalExpectedDocument",
]
