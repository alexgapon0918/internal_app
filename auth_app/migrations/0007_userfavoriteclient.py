# Generated for UserFavoriteClient model

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('auth_app', '0006_alter_internaluser_options'),
    ]

    operations = [
        migrations.CreateModel(
            name='UserFavoriteClient',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('client_id', models.IntegerField(help_text='The ID of the client from the Users table')),
                ('created_at', models.DateTimeField(auto_now_add=True, help_text='When the client was favorited')),
                ('user', models.ForeignKey(help_text='The internal user who favorited the client', on_delete=django.db.models.deletion.CASCADE, to='auth_app.internaluser')),
            ],
            options={
                'db_table': 'user_favorite_client',
                'app_label': 'auth_app',
            },
        ),
        migrations.AddIndex(
            model_name='userfavoriteclient',
            index=models.Index(fields=['user'], name='idx_favorite_user'),
        ),
        migrations.AddIndex(
            model_name='userfavoriteclient',
            index=models.Index(fields=['client_id'], name='idx_favorite_client'),
        ),
        migrations.AlterUniqueTogether(
            name='userfavoriteclient',
            unique_together={('user', 'client_id')},
        ),
    ]
