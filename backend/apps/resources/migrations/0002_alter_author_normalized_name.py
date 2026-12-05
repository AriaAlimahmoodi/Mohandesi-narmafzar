from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("resources", "0001_initial"),
    ]

    operations = [
        migrations.AlterField(
            model_name="author",
            name="normalized_name",
            field=models.CharField(
                blank=True,
                db_index=True,
                max_length=255,
            ),
        ),
    ]