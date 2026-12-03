from django.db import models
from django.conf import settings
from django.utils import timezone
import uuid


class User(models.Model):
    """Custom user model with OAuth support"""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField(unique=True)
    username = models.CharField(max_length=100, unique=True)
    password_hash = models.CharField(max_length=255, blank=True, null=True)
    full_name = models.CharField(max_length=255, blank=True)
    avatar_url = models.URLField(max_length=500, blank=True)
    provider = models.CharField(max_length=50, blank=True, null=True, db_index=True)
    provider_id = models.CharField(max_length=255, blank=True, null=True, db_index=True)
    is_active = models.BooleanField(default=True)
    is_superuser = models.BooleanField(default=False)
    # Tarayıcı kapansa da arka plan görevleri devam etsin mi?
    # Varsayılan: hayır. Yalnızca açıkça etkinleştiren hesaplarda çalışır.
    continue_in_background = models.BooleanField(default=False)
    email_verified = models.BooleanField(default=False)
    email_verification_token = models.CharField(max_length=255, blank=True, null=True)
    email_verification_sent_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    meta = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = 'users'
        indexes = [
            models.Index(fields=['email']),
            models.Index(fields=['username']),
            models.Index(fields=['provider']),
            models.Index(fields=['provider_id']),
            models.Index(fields=['email_verification_token']),
        ]

    def __str__(self):
        return self.email


class RefreshToken(models.Model):
    """
    Refresh token kaydı (rotating).

    Token düz metin olarak saklanmaz, sadece SHA-256 hash'i tutulur.
    Her kullanımda `rotated_at` dolar ve yeni bir token üretilir.
    Kullanılmış token tekrar gönderilirse aile iptal edilir (reuse detection).
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="refresh_tokens"
    )
    token_hash = models.CharField(max_length=64, unique=True, db_index=True)

    # Token ailesi: rotasyon boyunca aynı kalır, hırsızlıkta tüm aile iptal edilir
    family = models.CharField(max_length=64, db_index=True)
    session = models.CharField(max_length=32, db_index=True)

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    expires_at = models.DateTimeField(db_index=True)
    rotated_at = models.DateTimeField(null=True, blank=True)

    is_revoked = models.BooleanField(default=False, db_index=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_reason = models.CharField(max_length=32, blank=True)

    user_agent = models.CharField(max_length=400, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        db_table = "refresh_tokens"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "is_revoked"]),
            models.Index(fields=["family", "is_revoked"]),
            models.Index(fields=["session", "-created_at"]),
        ]

    def __str__(self):
        return f"{self.user.email} | {'revoked' if self.is_revoked else 'active'} | {self.created_at:%Y-%m-%d %H:%M}"

    @property
    def is_expired(self):
        from django.utils import timezone

        return self.expires_at <= timezone.now()


class Conversation(models.Model):
    """Root conversation container"""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='conversations',
        null=True,
        blank=True
    )
    # Uygulama kullanıcısı (agent_app.User) - sahiplik kontrolü için
    app_user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name='conversations', null=True, blank=True
    )
    title = models.CharField(max_length=500, blank=True)
    meta_data = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'conversations'
        ordering = ['-updated_at']
        indexes = [
            models.Index(fields=['user', '-updated_at']),
            models.Index(fields=['app_user', '-updated_at']),
        ]

    def __str__(self):
        return self.title or f'Conversation {self.id}'


class Node(models.Model):
    """Tree node representing a message in the conversation"""
    ROLE_CHOICES = [
        ('system', 'System'),
        ('user', 'User'),
        ('assistant', 'Assistant'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    conversation = models.ForeignKey(
        Conversation,
        on_delete=models.CASCADE,
        related_name='nodes'
    )
    parent = models.ForeignKey(
        'self',
        on_delete=models.CASCADE,
        related_name='children',
        null=True,
        blank=True
    )
    role = models.CharField(max_length=20, choices=ROLE_CHOICES)
    content = models.TextField()
    tokens_used = models.IntegerField(default=0)
    model = models.CharField(max_length=200, blank=True)
    meta_data = models.JSONField(default=dict, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'nodes'
        ordering = ['timestamp']
        indexes = [
            models.Index(fields=['conversation', 'parent']),
            models.Index(fields=['conversation', 'timestamp']),
        ]

    def __str__(self):
        return f'{self.role}: {self.content[:50]}'

    def get_path_to_root(self):
        """Return list of nodes from root to this node (inclusive)"""
        path = []
        current = self
        while current:
            path.append(current)
            current = current.parent
        return list(reversed(path))

    def get_descendants(self, include_self=False):
        """Get all descendant nodes"""
        descendants = []
        if include_self:
            descendants.append(self)
        for child in self.children.all():
            descendants.extend(child.get_descendants(include_self=True))
        return descendants


class Checkpoint(models.Model):
    """Snapshot of conversation state at a specific node"""
    SNAPSHOT_TYPES = [
        ('full', 'Full State'),
        ('settings', 'Agent Settings'),
        ('context', 'System Context'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    node = models.OneToOneField(
        Node,
        on_delete=models.CASCADE,
        related_name='checkpoint'
    )
    snapshot_type = models.CharField(max_length=20, choices=SNAPSHOT_TYPES, default='full')
    snapshot_data = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'checkpoints'
        ordering = ['-created_at']

    def __str__(self):
        return f'Checkpoint for {self.node} ({self.snapshot_type})'


class ErrorReport(models.Model):
    """Server-side error reports with full request context."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    request_id = models.CharField(max_length=32, db_index=True)
    exception_type = models.CharField(max_length=128)
    exception_message = models.TextField()
    traceback = models.TextField()
    context = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    resolved = models.BooleanField(default=False, db_index=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "error_reports"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["request_id", "-created_at"]),
            models.Index(fields=["exception_type", "-created_at"]),
        ]

    def __str__(self):
        return f"{self.exception_type}: {self.exception_message[:80]}"


class ClientErrorReport(models.Model):
    """Client-side error reports with full user action history."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session_id = models.CharField(max_length=64, db_index=True)
    request_id = models.CharField(max_length=32, db_index=True)
    error_message = models.TextField()
    error_stack = models.TextField(blank=True)
    error_source = models.CharField(max_length=32)  # unhandled, promise, console, etc.
    client_logs = models.JSONField(default=list)  # Full action history
    checkpoints = models.JSONField(default=list)  # 30-step sync points
    user_agent = models.TextField(blank=True)
    url = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    resolved = models.BooleanField(default=False, db_index=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "client_error_reports"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["session_id", "-created_at"]),
            models.Index(fields=["request_id", "-created_at"]),
        ]

    def __str__(self):
        return f"ClientError: {self.error_message[:80]} (session={self.session_id[:8]})"


class WhatsAppSession(models.Model):
    """User's WhatsApp Web session - each user connects their own account."""
    STATUS_CHOICES = [
        ('not_initialized', 'Not Initialized'),
        ('initializing', 'Initializing'),
        ('qr_ready', 'QR Code Ready'),
        ('pairing_code', 'Pairing Code'),
        ('pairing_retry', 'Pairing Retrying'),
        ('pairing_failed', 'Pairing Failed'),
        ('authenticated', 'Authenticated'),
        ('connected', 'Connected'),
        ('disconnected', 'Disconnected'),
        ('auth_failed', 'Auth Failed'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name='whatsapp_session'
    )
    status = models.CharField(max_length=32, choices=STATUS_CHOICES, default='not_initialized', db_index=True)
    
    # WhatsApp account info (populated when connected)
    phone_number = models.CharField(max_length=32, blank=True)
    pushname = models.CharField(max_length=255, blank=True)
    platform = models.CharField(max_length=64, blank=True)
    wid = models.CharField(max_length=64, blank=True)  # WhatsApp ID
    
    # Session data
    session_data = models.JSONField(default=dict, blank=True)  # Encrypted session backup
    last_qr_code = models.TextField(blank=True)  # Current QR code for display
    last_qr_at = models.DateTimeField(null=True, blank=True)
    
    # Connection tracking
    connected_at = models.DateTimeField(null=True, blank=True)
    disconnected_at = models.DateTimeField(null=True, blank=True)
    last_activity_at = models.DateTimeField(null=True, blank=True)
    
    # Settings
    auto_reconnect = models.BooleanField(default=True)
    notify_on_message = models.BooleanField(default=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'whatsapp_sessions'
        ordering = ['-updated_at']
        indexes = [
            models.Index(fields=['user', 'status']),
            models.Index(fields=['status', '-updated_at']),
        ]

    def __str__(self):
        return f"WhatsApp: {self.user.email} ({self.status})"

    @property
    def is_connected(self):
        return self.status == 'connected'

    def update_from_client(self, client_info):
        """Update from WhatsApp client info."""
        self.status = 'connected'
        self.phone_number = client_info.get('phone', '')
        self.pushname = client_info.get('pushname', '')
        self.platform = client_info.get('platform', '')
        self.wid = client_info.get('wid', '')
        self.connected_at = timezone.now()
        self.last_activity_at = timezone.now()
        self.save(update_fields=[
            'status', 'phone_number', 'pushname', 'platform', 'wid',
            'connected_at', 'last_activity_at', 'updated_at'
        ])

    def set_qr_code(self, qr_code):
        """Store QR code for display."""
        self.last_qr_code = qr_code
        self.last_qr_at = timezone.now()
        self.status = 'qr_ready'
        self.save(update_fields=['last_qr_code', 'last_qr_at', 'status', 'updated_at'])

    def clear_identity(self):
        """Bağlantı koptuğunda eski hesap bilgisini siler.

        Aksi halde 'Bağlı hesap: X' yazısı, canlı bağlantı yokken bile
        arayüzde görünmeye devam eder ve kullanıcıyı yanıltır.
        """
        self.phone_number = ''
        self.pushname = ''
        self.platform = ''
        self.wid = ''

    def set_disconnected(self, reason=''):
        """Mark as disconnected."""
        self.status = 'disconnected'
        self.disconnected_at = timezone.now()
        self.session_data = {'disconnect_reason': reason}
        self.clear_identity()
        self.save(update_fields=[
            'status', 'disconnected_at', 'session_data',
            'phone_number', 'pushname', 'platform', 'wid', 'updated_at'
        ])

    def set_auth_failed(self, reason=''):
        """Cihaz telefondan kaldırıldı / oturum geçersiz."""
        self.status = 'auth_failed'
        self.disconnected_at = timezone.now()
        self.session_data = {'auth_error': reason}
        self.clear_identity()
        self.save(update_fields=[
            'status', 'disconnected_at', 'session_data',
            'phone_number', 'pushname', 'platform', 'wid', 'updated_at'
        ])


class WhatsAppMessage(models.Model):
    """WhatsApp message history for each user."""
    DIRECTION_CHOICES = [
        ('inbound', 'Inbound'),
        ('outbound', 'Outbound'),
    ]
    
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('sent', 'Sent'),
        ('delivered', 'Delivered'),
        ('read', 'Read'),
        ('failed', 'Failed'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(
        WhatsAppSession, on_delete=models.CASCADE, related_name='messages'
    )
    
    # Message identification
    whatsapp_id = models.CharField(max_length=64, db_index=True)  # Message ID from WhatsApp
    chat_id = models.CharField(max_length=64, db_index=True)  # Chat ID (e.g., 123456789@c.us)
    
    # Message content
    direction = models.CharField(max_length=10, choices=DIRECTION_CHOICES)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default='pending')
    message_type = models.CharField(max_length=32)  # text, image, video, document, audio, etc.
    body = models.TextField(blank=True)
    
    # Media (if applicable)
    media_mimetype = models.CharField(max_length=128, blank=True)
    media_data = models.TextField(blank=True)  # Base64 encoded (or path to stored file)
    media_filename = models.CharField(max_length=255, blank=True)
    media_url = models.URLField(blank=True)  # Original WhatsApp media URL
    
    # Contact info
    from_number = models.CharField(max_length=32, db_index=True)
    from_name = models.CharField(max_length=255, blank=True)
    to_number = models.CharField(max_length=32, blank=True)
    
    # Chat info
    chat_name = models.CharField(max_length=255, blank=True)
    chat_is_group = models.BooleanField(default=False)
    
    # Timestamps
    timestamp = models.DateTimeField(db_index=True)  # When message was sent/received
    ack_timestamp = models.DateTimeField(null=True, blank=True)  # When ack received
    
    # Metadata
    raw_data = models.JSONField(default=dict, blank=True)  # Full raw message data
    
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'whatsapp_messages'
        ordering = ['-timestamp']
        indexes = [
            models.Index(fields=['session', 'chat_id', '-timestamp']),
            models.Index(fields=['session', 'direction', '-timestamp']),
            models.Index(fields=['session', 'status', '-timestamp']),
        ]
        constraints = [
            models.UniqueConstraint(fields=['whatsapp_id'], name='unique_whatsapp_message_id')
        ]

    def __str__(self):
        return f"{self.direction}: {self.body[:50]} ({self.chat_id})"


class WhatsAppChat(models.Model):
    """WhatsApp chat list for each user."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(
        WhatsAppSession, on_delete=models.CASCADE, related_name='chats'
    )
    
    # Chat identification
    chat_id = models.CharField(max_length=64, db_index=True)  # e.g., 123456789@c.us or 123456789-123456@g.us
    name = models.CharField(max_length=255, blank=True)
    is_group = models.BooleanField(default=False)
    
    # Group info (if applicable)
    group_owner = models.CharField(max_length=32, blank=True)
    group_participants = models.JSONField(default=list, blank=True)
    
    # Last message preview
    last_message_body = models.TextField(blank=True)
    last_message_from_me = models.BooleanField(default=False)
    last_message_at = models.DateTimeField(null=True, blank=True)
    unread_count = models.IntegerField(default=0)
    
    # Settings
    is_archived = models.BooleanField(default=False)
    is_muted = models.BooleanField(default=False)
    mute_until = models.DateTimeField(null=True, blank=True)
    is_pinned = models.BooleanField(default=False)
    
    # Metadata
    raw_data = models.JSONField(default=dict, blank=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'whatsapp_chats'
        ordering = ['-is_pinned', '-last_message_at', '-updated_at']
        indexes = [
            models.Index(fields=['session', 'is_archived', '-last_message_at']),
            models.Index(fields=['session', 'unread_count', '-last_message_at']),
        ]
        constraints = [
            models.UniqueConstraint(fields=['session', 'chat_id'], name='unique_session_chat')
        ]

    def __str__(self):
        return f"Chat: {self.name or self.chat_id} ({'Group' if self.is_group else 'Private'})"


class WhatsAppContact(models.Model):
    """WhatsApp contacts for each user."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(
        WhatsAppSession, on_delete=models.CASCADE, related_name='contacts'
    )
    
    # Contact identification
    contact_id = models.CharField(max_length=64, db_index=True)  # e.g., 123456789@c.us
    number = models.CharField(max_length=32, db_index=True)
    name = models.CharField(max_length=255, blank=True)
    pushname = models.CharField(max_length=255, blank=True)
    
    # Profile
    profile_pic_url = models.URLField(blank=True)
    status = models.TextField(blank=True)
    is_business = models.BooleanField(default=False)
    is_enterprise = models.BooleanField(default=False)
    
    # Metadata
    raw_data = models.JSONField(default=dict, blank=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'whatsapp_contacts'
        ordering = ['name', 'pushname', 'number']
        indexes = [
            models.Index(fields=['session', 'number']),
        ]
        constraints = [
            models.UniqueConstraint(fields=['session', 'contact_id'], name='unique_session_contact')
        ]

    def __str__(self):
        return f"Contact: {self.name or self.pushname or self.number}"


# ======================================================================
# Otonom proje uretimi (buildkit)
# ======================================================================
class BuildRun(models.Model):
    """Tek bir "proje yap" uretim kosusu.

    Dosya tarafi `task_runs/<run_id>.{plan,research,benchmark,blueprint}.json`
    ve `task_runs/<run_id>.log`; buradaki kayit sorgulanabilir/raporlanabilir
    tarafi. Pipeline DB'ye yazamazsa (migration uygulanmamissa) sessizce
    devam eder, dosya tarafi yetalidir.
    """

    STAGE_CHOICES = [
        ("research", "Arastirma"),
        ("benchmark", "Rakip analizi"),
        ("blueprint", "Spesifikasyon"),
        ("planning", "Plan"),
        ("building", "Uygulama"),
        ("reviewing", "Eleştiri"),
        ("polishing", "Son kontrol"),
        ("completed", "Tamamlandi"),
        ("partial", "Kismi"),
        ("aborted", "Durduruldu"),
        ("failed", "Hata"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run_id = models.CharField(max_length=32, unique=True, db_index=True)

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name="build_runs", null=True, blank=True,
    )
    project_id = models.CharField(max_length=64, blank=True, db_index=True)
    user_id_str = models.CharField(max_length=64, blank=True, db_index=True)

    request = models.TextField(blank=True)
    model = models.CharField(max_length=160, blank=True)

    status = models.CharField(max_length=24, default="queued", db_index=True)
    stage = models.CharField(max_length=24, choices=STAGE_CHOICES, default="research", db_index=True)
    progress = models.PositiveSmallIntegerField(default=0)
    rounds = models.PositiveSmallIntegerField(default=0)
    plan_total = models.PositiveIntegerField(default=0)

    # Kullaniciya teslim edilen kararlar
    user_requested_features = models.JSONField(default=list, blank=True)
    tech_stack = models.JSONField(default=dict, blank=True)
    blueprint = models.JSONField(default=dict, blank=True)
    research_summary = models.TextField(blank=True)
    benchmark_summary = models.JSONField(default=list, blank=True)
    summary = models.TextField(blank=True)
    stats = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "build_runs"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "-created_at"]),
            models.Index(fields=["status", "-created_at"]),
            models.Index(fields=["project_id", "-created_at"]),
        ]

    def __str__(self):
        return f"BuildRun {self.run_id[:8]} ({self.stage}/{self.status})"

    @property
    def is_finished(self):
        return self.status in ("completed", "partial", "aborted", "failed")


class ResearchDossier(models.Model):
    """Arastirma dosyasi (ne ogrenildi)."""

    # Baglanti FK yerine run_id (string) uzerinden kurulur: constraint ve
    # index'ler run_id uzerine kurulu, pipeline satirlari string ile eslesir.
    run_id = models.CharField(max_length=32, db_index=True)

    domain = models.CharField(max_length=200, blank=True)
    platform = models.CharField(max_length=32, blank=True)
    summary = models.TextField(blank=True)
    how_it_works = models.TextField(blank=True)
    domain_glossary = models.JSONField(default=list, blank=True)
    must_have_features = models.JSONField(default=list, blank=True)
    advanced_features = models.JSONField(default=list, blank=True)
    pitfalls = models.JSONField(default=list, blank=True)
    tech_recommendations = models.JSONField(default=list, blank=True)
    ux_principles = models.JSONField(default=list, blank=True)
    quality_checklists = models.JSONField(default=dict, blank=True)
    differentiation = models.JSONField(default=list, blank=True)
    open_questions = models.JSONField(default=list, blank=True)
    queries = models.JSONField(default=list, blank=True)
    stats = models.JSONField(default=dict, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "research_dossiers"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["run_id", "-created_at"])]

    def __str__(self):
        return f"Dossier: {self.domain or self.run_id[:8]}"


class ResearchSource(models.Model):
    """Arastirmada okunan tek bir kaynak."""

    dossier = models.ForeignKey(
        ResearchDossier, on_delete=models.CASCADE, related_name="sources", null=True, blank=True,
    )
    run_id = models.CharField(max_length=32, db_index=True)
    url = models.URLField(max_length=1000)
    title = models.CharField(max_length=400, blank=True)
    domain = models.CharField(max_length=200, blank=True)
    provider = models.CharField(max_length=40, blank=True)
    query = models.CharField(max_length=400, blank=True)
    notes = models.JSONField(default=dict, blank=True)
    relevance = models.FloatField(default=0.0)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "research_sources"
        ordering = ["-relevance", "domain"]
        indexes = [
            models.Index(fields=["run_id", "domain"]),
            models.Index(fields=["dossier", "-relevance"]),
        ]

    def __str__(self):
        return f"{self.domain or self.url[:40]} ({self.provider or '-'})"


class BuildPlanItem(models.Model):
    """Plan kalemi. Durumu worker her adimda guncelleyerek yazar."""

    STATUS_CHOICES = [
        ("pending", "Bekliyor"),
        ("in_progress", "Uygulaniyor"),
        ("done", "Tamamlandi"),
        ("failed", "Basarisiz"),
        ("skipped", "Atlandi"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # Baglanti FK yerine run_id (string) uzerinden kurulur: unique constraint
    # ve index'ler run_id uzerine kurulu, pipeline satirlari string ile eslesir.
    run_id = models.CharField(max_length=32, db_index=True)

    key = models.CharField(max_length=64, db_index=True)
    order = models.PositiveIntegerField(default=0)
    phase = models.CharField(max_length=32, default="foundation", db_index=True)
    source = models.CharField(max_length=16, default="plan")

    title = models.CharField(max_length=300)
    objective = models.TextField(blank=True)
    detail = models.TextField(blank=True)
    acceptance = models.JSONField(default=list, blank=True)
    expected_files = models.JSONField(default=list, blank=True)
    verify_command = models.CharField(max_length=220, blank=True)
    depends_on = models.JSONField(default=list, blank=True)
    complexity = models.PositiveSmallIntegerField(default=3)
    user_requested = models.BooleanField(default=False, db_index=True)

    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default="pending", db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    result_summary = models.TextField(blank=True)
    verify_output = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "build_plan_items"
        ordering = ["order"]
        constraints = [
            models.UniqueConstraint(fields=["run_id", "key"], name="unique_plan_item_key"),
        ]
        indexes = [
            models.Index(fields=["run_id", "order"]),
            models.Index(fields=["run_id", "status"]),
        ]

    def __str__(self):
        mark = {"done": "✓", "failed": "✗", "in_progress": "→"}.get(self.status, " ")
        return f"{mark} [{self.phase}] {self.title}"


# ======================================================================
# Video uretimi işleri
# ======================================================================
class VideoJob(models.Model):
    """Bir video uretim/duzenleme isi.

    Uzun suren isler arka plan thread'inde calisir; bu kayit durum/ilerleme
    ve cikti yolu icin tek kaynak (source of truth) olarak kullanilir.
    """

    MODE_CHOICES = [
        ("generate", "Uret"),
        ("edit", "Duzenle"),
        ("text_to_video", "Metinden video"),
        ("image_to_video", "Gorselden video"),
        ("slideshow", "Slayt"),
        ("song", "Müzik/Ses"),
        ("movie", "Film"),
    ]
    STATUS_CHOICES = [
        ("pending", "Bekliyor"),
        ("queued", "Kuyrukta"),
        ("running", "Calisiyor"),
        ("processing", "Isleniyor"),
        ("completed", "Tamamlandi"),
        ("failed", "Hata"),
        ("cancelled", "Iptal"),
    ]
    FORMAT_CHOICES = [
        ("mp4", "MP4"),
        ("gif", "GIF"),
        ("webm", "WebM"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="video_jobs",
        null=True, blank=True,
    )

    prompt = models.TextField(blank=True)
    mode = models.CharField(
        max_length=24, choices=MODE_CHOICES, default="generate", db_index=True
    )
    provider = models.CharField(max_length=32, blank=True, db_index=True)

    status = models.CharField(
        max_length=16, choices=STATUS_CHOICES, default="pending", db_index=True
    )
    progress = models.PositiveSmallIntegerField(default=0)

    # Uretim parametreleri
    duration = models.PositiveIntegerField(default=10)
    width = models.PositiveIntegerField(default=1920)
    height = models.PositiveIntegerField(default=1080)
    fps = models.PositiveSmallIntegerField(default=24)
    format = models.CharField(
        max_length=8, choices=FORMAT_CHOICES, default="mp4"
    )

    # Dosya yollari (media/ altinda, traversal reddedilir)
    output_path = models.CharField(max_length=500, blank=True)
    input_path = models.CharField(max_length=500, blank=True)
    thumbnail_path = models.CharField(max_length=500, blank=True)

    # Duzenleme istegi
    instruction = models.TextField(blank=True)

    # Sonuc / hata
    error = models.TextField(blank=True)
    result = models.JSONField(default=dict, blank=True)
    meta = models.JSONField(default=dict, blank=True)
    scenes = models.JSONField(default=list, blank=True)

    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "video_jobs"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "-created_at"]),
            models.Index(fields=["status", "-created_at"]),
            models.Index(fields=["mode", "-created_at"]),
        ]

    def __str__(self):
        return f"VideoJob {str(self.id)[:8]} ({self.mode}/{self.status})"

    @property
    def is_finished(self):
        return self.status in ("completed", "failed", "cancelled")

    # --- Uyumluluk kisayollari -------------------------------------------
    @property
    def resolution(self):
        return (self.width, self.height)

    @resolution.setter
    def resolution(self, value):
        if value is None:
            return
        if isinstance(value, str):
            parts = value.lower().replace("x", ",").split(",")
            if len(parts) >= 2:
                self.width = int(float(parts[0].strip()))
                self.height = int(float(parts[1].strip()))
            return
        if isinstance(value, (tuple, list)):
            if len(value) >= 2:
                self.width = int(value[0])
                self.height = int(value[1])
            return
        if isinstance(value, dict):
            if "width" in value:
                self.width = int(value["width"])
            if "height" in value:
                self.height = int(value["height"])
            return

    @property
    def fmt(self):
        return self.format

    @fmt.setter
    def fmt(self, value):
        if value:
            self.format = str(value).lower()

    @property
    def file_format(self):
        return self.format

    @file_format.setter
    def file_format(self, value):
        if value:
            self.format = str(value).lower()

    @property
    def output(self):
        return self.output_path

    @output.setter
    def output(self, value):
        self.output_path = value or ""




def scene_asset_upload_to(instance, filename):
    from django.utils.text import get_valid_filename
    name = get_valid_filename(filename or "asset.glb")
    user_part = "anon"
    try:
        if instance.user_id:
            user_part = str(instance.user_id)
    except Exception:
        pass
    scene_part = "unscoped"
    try:
        if instance.scene_id:
            scene_part = str(instance.scene_id)
    except Exception:
        pass
    return f"scenes/{user_part}/{scene_part}/{name}"


class Scene(models.Model):
    """3D sahne: obje grafi, kamera ve iskelet verilerini barindirir."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="scenes",
        null=True, blank=True,
    )
    name = models.CharField(max_length=200, default="Yeni Sahne")
    description = models.TextField(blank=True, default="")
    settings = models.JSONField(default=dict, blank=True)
    meta = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "scene_scenes"
        ordering = ["-updated_at", "-created_at"]
        indexes = [
            models.Index(fields=["user", "-updated_at"]),
        ]

    def __str__(self):
        return f"Scene {self.name} ({str(self.id)[:8]})"


class SceneAsset(models.Model):
    """Sahneye ait 3D dosya (glTF/glb) veya gorsel referans."""

    ASSET_TYPE_CHOICES = [
        ("gltf", "glTF/GLB"),
        ("image", "Image"),
        ("other", "Other"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="scene_assets",
        null=True, blank=True,
    )
    scene = models.ForeignKey(
        Scene, on_delete=models.CASCADE, related_name="assets",
        null=True, blank=True,
    )
    name = models.CharField(max_length=255, blank=True, default="")
    file = models.FileField(upload_to=scene_asset_upload_to, max_length=500, blank=True, null=True)
    file_type = models.CharField(max_length=20, choices=ASSET_TYPE_CHOICES, default="gltf")
    source_url = models.URLField(blank=True, default="")
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "scene_assets"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "-created_at"]),
            models.Index(fields=["scene", "-created_at"]),
        ]

    def __str__(self):
        return self.name or f"Asset {str(self.id)[:8]}"


class SceneNode(models.Model):
    """Sahne grafindaki dugum: obje, isik, kamera veya iskelet grubu."""

    NODE_TYPE_CHOICES = [
        ("object", "Object"),
        ("mesh", "Mesh"),
        ("group", "Group"),
        ("camera", "Camera"),
        ("light", "Light"),
        ("bone", "Bone"),
        ("skeleton", "Skeleton"),
        ("empty", "Empty"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    scene = models.ForeignKey(
        Scene, on_delete=models.CASCADE, related_name="nodes",
    )
    parent = models.ForeignKey(
        "self", on_delete=models.CASCADE, related_name="children",
        null=True, blank=True,
    )
    asset = models.ForeignKey(
        SceneAsset, on_delete=models.SET_NULL, related_name="nodes",
        null=True, blank=True,
    )
    name = models.CharField(max_length=200, default="Node")
    node_type = models.CharField(max_length=30, choices=NODE_TYPE_CHOICES, default="object")
    components = models.JSONField(default=dict, blank=True)
    sort_order = models.IntegerField(default=0)
    visible = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "scene_nodes"
        ordering = ["sort_order", "created_at"]
        indexes = [
            models.Index(fields=["scene", "sort_order"]),
            models.Index(fields=["scene", "parent"]),
        ]

    def __str__(self):
        return f"{self.name} ({self.node_type})"




class EntityClass(models.Model):
    """Varlik sinifi/sablonu (ornegin Insan, Kilic). Tum uretim bu siniflardan turetilir."""

    CATEGORY_CHOICES = [
        ("character", "Character"),
        ("human", "Human"),
        ("creature", "Creature"),
        ("prop", "Prop"),
        ("weapon", "Weapon"),
        ("vehicle", "Vehicle"),
        ("environment", "Environment"),
        ("camera", "Camera"),
        ("light", "Light"),
        ("other", "Other"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="entity_classes",
        null=True, blank=True,
    )
    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=220, blank=True, default="")
    category = models.CharField(max_length=40, choices=CATEGORY_CHOICES, default="other")
    description = models.TextField(blank=True, default="")
    # components_template: identity, transform, mesh, skeleton, animation, physics, render
    components_template = models.JSONField(default=dict, blank=True)
    # skeleton_template: explicit bones/joints hierarchy for quick access
    skeleton_template = models.JSONField(default=dict, blank=True)
    render_template = models.JSONField(default=dict, blank=True)
    parameters = models.JSONField(default=dict, blank=True)
    is_system = models.BooleanField(default=False)
    version = models.IntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "entity_classes"
        ordering = ["category", "name", "-updated_at"]
        indexes = [
            models.Index(fields=["user", "category"]),
            models.Index(fields=["is_system", "category"]),
        ]

    def __str__(self):
        return f"{self.name} ({self.category})"


class EntityInstance(models.Model):
    """Bir EntityClass'in somut ornegi; sahneye yerlestirilmeden once/sonra izlenebilir."""

    STATUS_CHOICES = [
        ("draft", "Draft"),
        ("generated", "Generated"),
        ("rendered", "Rendered"),
        ("placed", "Placed"),
        ("archived", "Archived"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="entity_instances",
        null=True, blank=True,
    )
    entity_class = models.ForeignKey(
        EntityClass, on_delete=models.CASCADE, related_name="instances",
    )
    scene = models.ForeignKey(
        Scene, on_delete=models.SET_NULL, related_name="entity_instances",
        null=True, blank=True,
    )
    node = models.ForeignKey(
        SceneNode, on_delete=models.SET_NULL, related_name="entity_instances",
        null=True, blank=True,
    )
    asset = models.ForeignKey(
        SceneAsset, on_delete=models.SET_NULL, related_name="entity_instances",
        null=True, blank=True,
    )
    name = models.CharField(max_length=200)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="draft")
    components = models.JSONField(default=dict, blank=True)  # resolved/overridden
    parameters = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "entity_instances"
        ordering = ["-updated_at", "-created_at"]
        indexes = [
            models.Index(fields=["user", "-updated_at"]),
            models.Index(fields=["entity_class", "-updated_at"]),
            models.Index(fields=["scene", "-updated_at"]),
        ]

    def __str__(self):
        return f"{self.name} [{self.status}]"


class LearnedEntityKnowledge(models.Model):
    """3D varlık/sınıf için araştırma ile öğrenilen (şablonsuz) bilgi modeli."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="learned_entity_knowledge",
        null=True, blank=True,
    )
    concept = models.CharField(max_length=200, db_index=True)
    normalized_concept = models.CharField(max_length=220, db_index=True, blank=True, default="")
    category = models.CharField(max_length=40, blank=True, default="other")
    # Bottom-up hiyerarşi: en temel katmandan yukarıya (katmanlar/parçalar/bileşim)
    hierarchy = models.JSONField(default=dict, blank=True)
    # Çıkarılmış özellikler/bileşenler/parametreler/fizik/animasyon/render ipuçları
    features = models.JSONField(default=dict, blank=True)
    # Araştırma kaynakları ve özetler
    sources = models.JSONField(default=list, blank=True)
    research_summary = models.TextField(blank=True, default="")
    research_history = models.JSONField(default=list, blank=True)
    confidence = models.FloatField(default=0.0)
    research_count = models.IntegerField(default=0)
    last_researched_at = models.DateTimeField(null=True, blank=True)
    # Dinamik olarak üretilen sınıf spec'i (EntityClass alanlarına map edilebilir)
    learned_spec = models.JSONField(default=dict, blank=True)
    entity_class = models.ForeignKey(
        EntityClass, on_delete=models.SET_NULL, related_name="learned_knowledge",
        null=True, blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "learned_entity_knowledge"
        ordering = ["-updated_at", "-created_at"]
        indexes = [
            models.Index(fields=["user", "normalized_concept"]),
            models.Index(fields=["normalized_concept", "-updated_at"]),
            models.Index(fields=["category", "-updated_at"]),
        ]

    def __str__(self):
        return f"{self.concept} ({self.category})"


class LearnedVideoKnowledge(models.Model):
    """Video üretimi için başarı/araştırma ile öğrenilen ayrı bilgi modeli."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="learned_video_knowledge",
        null=True, blank=True,
    )
    key = models.CharField(max_length=200, db_index=True, blank=True, default="global")
    # Öğrenilmiş profil/kurallar/tercihler (prompt kalıpları, ayarlar, sağlayıcı başarıları vb.)
    profile = models.JSONField(default=dict, blank=True)
    insights = models.JSONField(default=list, blank=True)
    sources = models.JSONField(default=list, blank=True)
    research_summary = models.TextField(blank=True, default="")
    research_history = models.JSONField(default=list, blank=True)
    successful_jobs = models.IntegerField(default=0)
    failed_jobs = models.IntegerField(default=0)
    last_learned_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "learned_video_knowledge"
        ordering = ["-updated_at", "-created_at"]
        indexes = [
            models.Index(fields=["user", "key"]),
            models.Index(fields=["key", "-updated_at"]),
        ]

    def __str__(self):
        scope = self.user_id or "global"
        return f"video:{self.key}:{scope}"


class SceneGenerationJob(models.Model):
    """3D sahne/varlık üretimi için async job (procedural + harici sağlayıcı hook)."""

    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("queued", "Queued"),
        ("running", "Running"),
        ("completed", "Completed"),
        ("failed", "Failed"),
    ]
    MODE_CHOICES = [
        ("procedural", "Procedural"),
        ("text_to_3d", "Text to 3D"),
        ("image_to_3d", "Image to 3D"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="scene_generation_jobs",
        null=True, blank=True,
    )
    scene = models.ForeignKey(
        Scene, on_delete=models.SET_NULL, related_name="generation_jobs",
        null=True, blank=True,
    )
    entity_class = models.ForeignKey(
        EntityClass, on_delete=models.SET_NULL, related_name="generation_jobs",
        null=True, blank=True,
    )
    provider = models.CharField(max_length=32, default="procedural", db_index=True)
    mode = models.CharField(max_length=32, choices=MODE_CHOICES, default="procedural")
    prompt = models.TextField(blank=True, default="")
    input_path = models.CharField(max_length=500, blank=True, default="")
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default="pending", db_index=True)
    progress = models.PositiveSmallIntegerField(default=0)
    output_asset = models.ForeignKey(
        SceneAsset, on_delete=models.SET_NULL, related_name="generation_jobs",
        null=True, blank=True,
    )
    output_node = models.ForeignKey(
        SceneNode, on_delete=models.SET_NULL, related_name="generation_jobs",
        null=True, blank=True,
    )
    parameters = models.JSONField(default=dict, blank=True)
    result = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True, default="")
    consistency = models.JSONField(default=dict, blank=True)  # locked_fields, stable_id snapshot
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "scene_generation_jobs"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "-created_at"]),
            models.Index(fields=["status", "-created_at"]),
            models.Index(fields=["scene", "-created_at"]),
        ]

    def __str__(self):
        return f"3DJob {str(self.id)[:8]} ({self.provider}/{self.status})"


class FilmProject(models.Model):
    """Film projesi: sequence, shot, canonical world ve asset'leri kapsar."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="film_projects",
    )
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="")
    status = models.CharField(max_length=24, default="draft", db_index=True)
    settings = models.JSONField(default=dict, blank=True)
    active_sequence = models.ForeignKey(
        "FilmSequence", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "film_projects"
        ordering = ["-updated_at", "-created_at"]
        indexes = [
            models.Index(fields=["user", "-updated_at"]),
            models.Index(fields=["status", "-updated_at"]),
        ]

    def __str__(self):
        return f"{self.title} ({str(self.id)[:8]})"


class WorldBible(models.Model):
    """Projenin canonical dunya tanimi: stil, ozet ve sureklilik kurallari."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.OneToOneField(
        FilmProject, on_delete=models.CASCADE, related_name="world_bible",
    )
    summary = models.TextField(blank=True, default="")
    style_bible = models.JSONField(default=dict, blank=True)
    continuity_rules = models.JSONField(default=dict, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "film_world_bibles"
        ordering = ["-updated_at"]
        indexes = [
            models.Index(fields=["project", "-updated_at"]),
        ]

    def __str__(self):
        return f"WorldBible {self.project_id}"


class WorldEntity(models.Model):
    """Film boyunca yeniden kullanilan canonical varlik (karakter, prop, set...)."""

    KIND_CHOICES = [
        ("character", "Character"),
        ("prop", "Prop"),
        ("vehicle", "Vehicle"),
        ("set", "Set"),
        ("sound", "Sound"),
        ("image", "Image"),
        ("other", "Other"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        FilmProject, on_delete=models.CASCADE, related_name="world_entities",
    )
    entity_class = models.ForeignKey(
        EntityClass, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="world_entities",
    )
    canonical_name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=220, blank=True, default="")
    kind = models.CharField(
        max_length=24, choices=KIND_CHOICES, default="other", db_index=True,
    )
    components = models.JSONField(default=dict, blank=True)
    state = models.JSONField(default=dict, blank=True)
    identity_lock = models.JSONField(default=list, blank=True)
    created_from = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "film_world_entities"
        ordering = ["canonical_name", "-updated_at"]
        indexes = [
            models.Index(fields=["project", "-updated_at"]),
            models.Index(fields=["project", "kind"]),
        ]

    def __str__(self):
        return f"{self.canonical_name} ({self.kind})"


class WorldAsset(models.Model):
    """World entity'ye bagli kullanici/AI asset kaydi ve donusum lineage'i."""

    KIND_CHOICES = [
        ("2d_image", "2D Image"),
        ("3d_model", "3D Model"),
        ("audio", "Audio"),
        ("video", "Video"),
        ("texture", "Texture"),
        ("other", "Other"),
    ]
    SOURCE_CHOICES = [
        ("upload", "Upload"),
        ("generated", "Generated"),
        ("imported", "Imported"),
    ]
    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("analyzing", "Analyzing"),
        ("ready", "Ready"),
        ("converting", "Converting"),
        ("failed", "Failed"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        FilmProject, on_delete=models.CASCADE, related_name="world_assets",
    )
    world_entity = models.ForeignKey(
        WorldEntity, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="assets",
    )
    scene_asset = models.ForeignKey(
        SceneAsset, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="world_assets",
    )
    name = models.CharField(max_length=255, blank=True, default="")
    kind = models.CharField(
        max_length=24, choices=KIND_CHOICES, default="other", db_index=True,
    )
    source = models.CharField(
        max_length=24, choices=SOURCE_CHOICES, default="upload", db_index=True,
    )
    status = models.CharField(
        max_length=24, choices=STATUS_CHOICES, default="pending", db_index=True,
    )
    analysis = models.JSONField(default=dict, blank=True)
    derived_from = models.JSONField(default=list, blank=True)
    transform_job = models.ForeignKey(
        SceneGenerationJob, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="world_assets",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "film_world_assets"
        ordering = ["-updated_at", "-created_at"]
        indexes = [
            models.Index(fields=["project", "-updated_at"]),
            models.Index(fields=["world_entity", "-updated_at"]),
            models.Index(fields=["project", "kind"]),
        ]

    def __str__(self):
        return self.name or f"WorldAsset {str(self.id)[:8]} ({self.kind})"


class WorldEntityStateRevision(models.Model):
    """Canonical world entity durumunun degismez gecmis kaydi."""

    SOURCE_CHOICES = [
        ("prompt", "Prompt"),
        ("edit", "Edit"),
        ("manual", "Manual"),
        ("system", "System"),
        ("asset", "Asset"),
        ("asset_convert", "Asset Convert"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    world_entity = models.ForeignKey(
        WorldEntity, on_delete=models.CASCADE, related_name="revisions",
    )
    scene = models.ForeignKey(
        Scene, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="world_entity_revisions",
    )
    shot = models.ForeignKey(
        "FilmShot", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="entity_state_revisions",
    )
    source = models.CharField(
        max_length=24, choices=SOURCE_CHOICES, default="system", db_index=True,
    )
    patch = models.JSONField(default=dict, blank=True)
    snapshot = models.JSONField(default=dict, blank=True)
    actor_user = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="world_entity_revisions",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "world_entity_state_revisions"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["world_entity", "-created_at"]),
            models.Index(fields=["shot", "-created_at"]),
        ]

    def __str__(self):
        return f"Revision {str(self.id)[:8]} ({self.source})"


class FilmSequence(models.Model):
    """Film icindeki bolum/sira; shot'lari gruplar."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        FilmProject, on_delete=models.CASCADE, related_name="sequences",
    )
    name = models.CharField(max_length=200)
    order = models.IntegerField(default=0)
    synopsis = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "film_sequences"
        ordering = ["order", "created_at"]
        indexes = [
            models.Index(fields=["project", "order"]),
            models.Index(fields=["project", "-updated_at"]),
        ]

    def __str__(self):
        return f"{self.name} [{self.order}]"


class FilmShot(models.Model):
    """Oynatilabilir bir Scene'e bagli film shot'i."""

    STATUS_CHOICES = [
        ("draft", "Draft"),
        ("ready", "Ready"),
        ("rendering", "Rendering"),
        ("rendered", "Rendered"),
        ("archived", "Archived"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        FilmProject, on_delete=models.CASCADE, related_name="shots",
    )
    sequence = models.ForeignKey(
        FilmSequence, on_delete=models.CASCADE, related_name="shots",
    )
    scene = models.ForeignKey(
        Scene, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="film_shots",
    )
    order = models.IntegerField(default=0)
    title = models.CharField(max_length=200, blank=True, default="")
    summary = models.TextField(blank=True, default="")
    prompt = models.TextField(blank=True, default="")
    status = models.CharField(
        max_length=24, choices=STATUS_CHOICES, default="draft", db_index=True,
    )
    duration_sec = models.FloatField(default=0.0)
    continuity_snapshot = models.JSONField(default=dict, blank=True)
    render_job = models.ForeignKey(
        SceneGenerationJob, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="film_shots",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "film_shots"
        ordering = ["order", "created_at"]
        indexes = [
            models.Index(fields=["sequence", "order"]),
            models.Index(fields=["project", "-updated_at"]),
        ]

    def __str__(self):
        return self.title or f"Shot {self.order} ({str(self.id)[:8]})"


class SceneBinding(models.Model):
    """SceneNode ile canonical WorldEntity/WorldAsset arasindaki bag."""

    BINDING_TYPE_CHOICES = [
        ("instance", "Instance"),
        ("prop", "Prop"),
        ("audio", "Audio"),
        ("camera", "Camera"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    scene = models.ForeignKey(
        Scene, on_delete=models.CASCADE, related_name="film_bindings",
    )
    node = models.ForeignKey(
        SceneNode, on_delete=models.CASCADE, related_name="film_bindings",
    )
    world_entity = models.ForeignKey(
        WorldEntity, on_delete=models.CASCADE, related_name="scene_bindings",
    )
    world_asset = models.ForeignKey(
        WorldAsset, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="scene_bindings",
    )
    binding_type = models.CharField(
        max_length=24, choices=BINDING_TYPE_CHOICES, default="instance",
        db_index=True,
    )
    locked_fields = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "scene_bindings"
        ordering = ["-updated_at"]
        indexes = [
            models.Index(fields=["scene", "node"]),
            models.Index(fields=["world_entity", "-updated_at"]),
        ]

    def __str__(self):
        return f"Binding {str(self.id)[:8]} ({self.binding_type})"


def chat_attachment_upload_to(instance, filename):
    from django.utils.text import get_valid_filename

    name = get_valid_filename(filename or "attachment")
    user_part = str(getattr(instance, "user_id", None) or "anon")
    token = uuid.uuid4().hex
    return f"chat_uploads/{user_part}/{token}_{name}"


class ChatAttachment(models.Model):
    """Sohbet mesajlarına bağlı, kullanıcıya ait dosya eki."""

    KIND_CHOICES = [
        ("image", "Image"),
        ("video", "Video"),
        ("file", "File"),
        ("3d_model", "3D Model"),
        ("other", "Other"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="chat_attachments"
    )
    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="chat_attachments"
    )
    node = models.ForeignKey(
        Node, on_delete=models.SET_NULL, related_name="chat_attachments",
        null=True, blank=True,
    )
    kind = models.CharField(max_length=20, choices=KIND_CHOICES, default="file")
    name = models.CharField(max_length=255)
    mime_type = models.CharField(max_length=255, blank=True, default="")
    size = models.PositiveBigIntegerField(default=0)
    file = models.FileField(upload_to=chat_attachment_upload_to, max_length=500)
    meta = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "chat_attachments"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "-created_at"]),
            models.Index(fields=["conversation", "-created_at"]),
        ]

    def __str__(self):
        return self.name or f"ChatAttachment {str(self.id)[:8]}"


class ImageJob(models.Model):
    """2D AI görsel üretim işi (VideoJob ile paralel)."""

    MODE_CHOICES = [
        ("generate", "Generate"),
        ("edit", "Edit"),
    ]
    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("queued", "Queued"),
        ("running", "Running"),
        ("processing", "Processing"),
        ("completed", "Completed"),
        ("failed", "Failed"),
        ("cancelled", "Cancelled"),
    ]
    FORMAT_CHOICES = [
        ("png", "PNG"),
        ("jpg", "JPG"),
        ("jpeg", "JPEG"),
        ("webp", "WebP"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="image_jobs",
        null=True, blank=True,
    )
    prompt = models.TextField(blank=True, default="")
    mode = models.CharField(
        max_length=24, choices=MODE_CHOICES, default="generate", db_index=True
    )
    provider = models.CharField(max_length=32, blank=True, default="", db_index=True)
    status = models.CharField(
        max_length=16, choices=STATUS_CHOICES, default="pending", db_index=True
    )
    progress = models.PositiveSmallIntegerField(default=0)
    width = models.PositiveIntegerField(default=1024)
    height = models.PositiveIntegerField(default=1024)
    format = models.CharField(
        max_length=8, choices=FORMAT_CHOICES, default="png"
    )
    output_path = models.CharField(max_length=500, blank=True, default="")
    input_path = models.CharField(max_length=500, blank=True, default="")
    thumbnail_path = models.CharField(max_length=500, blank=True, default="")
    error = models.TextField(blank=True, default="")
    result = models.JSONField(default=dict, blank=True)
    meta = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "image_jobs"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "-created_at"]),
            models.Index(fields=["status", "-created_at"]),
        ]

    def __str__(self):
        return f"ImageJob {str(self.id)[:8]} ({self.mode}/{self.status})"

    @property
    def is_finished(self):
        return self.status in ("completed", "failed", "cancelled")

# NEURAL CORE modelleri (agent_app uygulamasına bağlı)
from .neural_core.models import (  # noqa: E402,F401
    NeuralDiscovery,
    NeuralExperience,
    NeuralGoal,
    NeuralPreference,
    NeuralProposal,
    NeuralRun,
    NeuralToolApproval,
)

# Admin paneli modelleri (migration için bulunabilir olmalı)
from . import admin_models  # noqa: E402,F401