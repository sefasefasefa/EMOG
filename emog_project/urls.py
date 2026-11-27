"""
URL configuration for emog_project project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.contrib.staticfiles.views import serve as static_serve
from django.urls import include, path, re_path

urlpatterns = [
    path('admin/', admin.site.urls),
    path('audit/', include('audit.urls')),
    path('', include('agent_app.urls')),
]

# runserver statik dosyaları otomatik serve eder; waitress/gunicorn gibi WSGI
# sunucularında bu davranış yoktur. /static/ isteklerini staticfiles finders
# üzerinden serve ederek HTML 404 dönmesini engelle. insecure=True: DEBUG
# kapalıyken de çalışır (test runner DEBUG=False kullanır); finders yalnızca
# yapılandırılmış static dizinlerindeki dosyaları döndürdüğü için güvenlidir.
urlpatterns += [
    re_path(r'^static/(?P<path>.*)$', static_serve, {'insecure': True}),
]
